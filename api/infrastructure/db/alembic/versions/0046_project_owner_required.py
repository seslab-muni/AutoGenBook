"""projects.owner_id NOT NULL, and an owner's account can no longer be deleted out from under it

Revision ID: 0046_project_owner_required
Revises: 0045_project_collaborators
Create Date: 2026-12-25 18:00:00.000000

Issue #341: every project has exactly one owner. 0044 gave every ownerless
project one; this first runs the same assignment again for any project that
lost its owner since (only possible through raw SQL), then makes the column
NOT NULL and switches its foreign key from ON DELETE SET NULL to RESTRICT
(accounts are never deleted, only deactivated).

If a project still has no owner - only possible when no active account exists
- the upgrade stops with an error naming the projects; the api pod then
crash-loops until an owner is set (`python -m api.scripts.projects set-owner`)
or an account is created. Alembic runs the pending migrations in one
transaction, so such a failure rolls 0044 and 0045 back too: to where the
upgrade started, or to 0031 when it started below 0032 (0032 commits what came
before it to add an enum value); nothing is half-applied.

Locks: ACCESS EXCLUSIVE on `projects` (the NOT NULL check reads every row; a
small table) and SHARE ROW EXCLUSIVE on `users` (dropping and re-adding the
foreign key, which re-checks every project row), with a 3 s lock timeout.
Downgrade restores the nullable column and SET NULL.
"""
from __future__ import annotations

import logging
import os
import uuid
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '0046_project_owner_required'
down_revision: Union[str, None] = '0045_project_collaborators'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

logger = logging.getLogger("alembic.runtime.migration")

_FK = "fk_projects_owner_id_users"
_FALLBACK_EMAIL_ENV = "PROJECT_OWNER_FALLBACK_EMAIL"
# 0044's rules, frozen here (a migration does not import another's code).
_RUN_STARTER = sa.text(
    "SELECT r.started_by FROM runs r JOIN users u ON u.id = r.started_by "
    "WHERE r.project_id = :project AND u.is_active ORDER BY r.queued_at, r.id LIMIT 1"
)
_COMMENT_AUTHOR = sa.text(
    "SELECT c.author_id FROM node_comments c JOIN users u ON u.id = c.author_id "
    "WHERE c.project_id = :project AND u.is_active ORDER BY c.created_at, c.id LIMIT 1"
)


def _assign_owners(conn: sa.Connection) -> list[uuid.UUID]:
    """0044's assignment for projects without an owner; the ones it could not fill."""
    orphans = conn.execute(sa.text("SELECT id FROM projects WHERE owner_id IS NULL ORDER BY created_at, id")).scalars().all()
    if not orphans:
        return []
    email = os.environ.get(_FALLBACK_EMAIL_ENV, "").strip().lower()
    fallback = conn.execute(sa.text("SELECT id FROM users WHERE email = :e"), {"e": email}).scalar() if email else None
    earliest_active = conn.execute(sa.text("SELECT id FROM users WHERE is_active ORDER BY created_at, id LIMIT 1")).scalar()
    left = []
    for project in orphans:
        owner = (
            fallback
            or conn.execute(_RUN_STARTER, {"project": project}).scalar()
            or conn.execute(_COMMENT_AUTHOR, {"project": project}).scalar()
            or earliest_active
        )
        if owner is None:
            left.append(project)
            continue
        conn.execute(
            sa.text("UPDATE projects SET owner_id = :owner WHERE id = :project AND owner_id IS NULL"),
            {"owner": owner, "project": project},
        )
        logger.info("project %s: owner set to user %s", project, owner)
    return left


def upgrade() -> None:
    # Old pods keep serving during the rollout: while this waits for its locks, their reads of
    # `projects` queue behind it, so it gives up early (the pod restarts and tries again).
    op.execute("SET LOCAL lock_timeout = '3s'")
    left = _assign_owners(op.get_bind())
    if left:
        raise RuntimeError(
            f"{len(left)} project(s) have no owner and there is no active account to give them to "
            f"({', '.join(map(str, left[:10]))}{', ...' if len(left) > 10 else ''}). Create an account "
            "(python -m api.scripts.users create) or set PROJECT_OWNER_FALLBACK_EMAIL, then start again."
        )
    op.drop_constraint(_FK, "projects", type_="foreignkey")
    op.alter_column("projects", "owner_id", existing_type=sa.Uuid(), nullable=False)
    op.create_foreign_key(_FK, "projects", "users", ["owner_id"], ["id"], ondelete="RESTRICT")


def downgrade() -> None:
    op.drop_constraint(_FK, "projects", type_="foreignkey")
    op.alter_column("projects", "owner_id", existing_type=sa.Uuid(), nullable=True)
    op.create_foreign_key(_FK, "projects", "users", ["owner_id"], ["id"], ondelete="SET NULL")
