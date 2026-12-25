"""project_members, files.uploaded_by, source_jobs.requested_by; every project gets an owner

Revision ID: 0044_project_members
Revises: 0043_review_round_kept
Create Date: 2026-12-25 12:00:00.000000

Issue #341 (private projects). Additive DDL:

* `project_members`: a user's role (editor, reviewer, reader) in a project they
  do not own; soft-deleted on leave/removal, so the unique index on
  (project, user) is partial on live rows. The owner stays `projects.owner_id`.
* `files.uploaded_by` and `source_jobs.requested_by` (both NULL for older rows):
  who may attach or delete an upload, and whose key a source job runs on.

Data: a project whose `owner_id` is NULL (created before accounts existed, live
or soft-deleted) gets an owner, the first of:

1. the user `PROJECT_OWNER_FALLBACK_EMAIL` names, when it is set and exists;
2. the active user who started the project's earliest run;
3. the active author of the project's earliest human comment or suggestion;
4. the earliest-created active user.

Otherwise (no users at all) it stays NULL. A deactivated owner stays owner.
Every assignment is logged. Never raises on data: it runs at API start. A second
upgrade changes nothing (no NULL owner left to fill). Downgrade drops the table
(every membership, removed ones included, is lost) and the two columns; the
owners it assigned stay.
"""
from __future__ import annotations

import logging
import os
import uuid
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '0044_project_members'
down_revision: Union[str, None] = '0043_review_round_kept'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

logger = logging.getLogger("alembic.runtime.migration")

_FALLBACK_EMAIL_ENV = "PROJECT_OWNER_FALLBACK_EMAIL"

# Only active accounts: a project handed to someone who cannot sign in helps nobody.
_RUN_STARTER = sa.text(
    "SELECT r.started_by FROM runs r JOIN users u ON u.id = r.started_by "
    "WHERE r.project_id = :project AND u.is_active ORDER BY r.queued_at, r.id LIMIT 1"
)
_COMMENT_AUTHOR = sa.text(
    "SELECT c.author_id FROM node_comments c JOIN users u ON u.id = c.author_id "
    "WHERE c.project_id = :project AND u.is_active ORDER BY c.created_at, c.id LIMIT 1"
)


def _fallback_user(conn: sa.Connection) -> uuid.UUID | None:
    email = os.environ.get(_FALLBACK_EMAIL_ENV, "").strip().lower()
    if not email:
        return None
    user_id = conn.execute(sa.text("SELECT id FROM users WHERE email = :email"), {"email": email}).scalar()
    if user_id is None:
        logger.warning("%s names no account; using the other fallbacks", _FALLBACK_EMAIL_ENV)
    return user_id


def _assign_owners(conn: sa.Connection) -> None:
    orphans = conn.execute(
        sa.text("SELECT id FROM projects WHERE owner_id IS NULL ORDER BY created_at, id")
    ).scalars().all()
    if not orphans:
        return
    fallback = _fallback_user(conn)
    earliest_active = conn.execute(
        sa.text("SELECT id FROM users WHERE is_active ORDER BY created_at, id LIMIT 1")
    ).scalar()
    for project in orphans:
        owner, reason = fallback, _FALLBACK_EMAIL_ENV
        if owner is None:
            owner, reason = conn.execute(_RUN_STARTER, {"project": project}).scalar(), "earliest run starter"
        if owner is None:
            owner, reason = conn.execute(_COMMENT_AUTHOR, {"project": project}).scalar(), "earliest comment author"
        if owner is None:
            owner, reason = earliest_active, "earliest active user"
        if owner is None:
            logger.warning("project %s has no owner and there is no user to give it to", project)
            continue
        conn.execute(
            sa.text("UPDATE projects SET owner_id = :owner WHERE id = :project AND owner_id IS NULL"),
            {"owner": owner, "project": project},
        )
        logger.info("project %s: owner set to user %s (%s)", project, owner, reason)


def upgrade() -> None:
    # The ALTERs below take ACCESS EXCLUSIVE locks on `files` and `source_jobs` while the old
    # pods still serve: give up (the pod restarts and retries) rather than queue every reader
    # behind a long-running transaction.
    op.execute("SET LOCAL lock_timeout = '10s'")
    op.create_table(
        "project_members",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("role", sa.Text(), nullable=False),
        sa.Column("added_by", sa.Uuid(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("removed_by", sa.Uuid(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.CheckConstraint("role IN ('editor', 'reviewer', 'reader')", name="ck_project_members_role"),
    )
    op.create_index(
        "uq_project_members_active",
        "project_members",
        ["project_id", "user_id"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.create_index(
        "ix_project_members_user_active",
        "project_members",
        ["user_id"],
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.add_column(
        "files",
        sa.Column("uploaded_by", sa.Uuid(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
    )
    op.create_index("ix_files_uploaded_by", "files", ["uploaded_by"])
    op.add_column(
        "source_jobs",
        sa.Column("requested_by", sa.Uuid(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
    )
    _assign_owners(op.get_bind())


def downgrade() -> None:
    op.drop_column("source_jobs", "requested_by")
    op.drop_index("ix_files_uploaded_by", table_name="files")
    op.drop_column("files", "uploaded_by")
    op.drop_index("ix_project_members_user_active", table_name="project_members")
    op.drop_index("uq_project_members_active", table_name="project_members")
    op.drop_table("project_members")
