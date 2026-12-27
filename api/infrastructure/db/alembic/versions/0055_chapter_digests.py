"""chapter digests: a summary and key terms per chapter, a glossary for the book

Revision ID: 0055_chapter_digests
Revises: 0054_project_ai_statement
Create Date: 2026-12-27 03:00:00.000000

Issue #449: `projects.chapter_digests` (off by default, also for every existing
project) makes runs draft a chapter's summary and key terms (the engine's
`--digests`) and exports print them with a glossary. `chapter_digests` holds one
live digest per chapter, `chapter_digest_versions` its history. Run kind
`digest` drafts digests of the text as it stands (`--draft-digests`). The
downgrade drops the tables and the setting and removes those runs.
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0055_chapter_digests"
down_revision: Union[str, None] = "0054_project_ai_statement"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _jsonb() -> sa.types.TypeEngine:
    return postgresql.JSONB().with_variant(sa.JSON(), "sqlite")


def upgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        with op.get_context().autocommit_block():
            op.execute("ALTER TYPE run_kind ADD VALUE IF NOT EXISTS 'digest'")
    op.add_column(
        "projects",
        sa.Column("chapter_digests", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.create_table(
        "chapter_digests",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("node_id", sa.Uuid(), nullable=False),
        sa.Column("summary", sa.Text(), server_default="", nullable=False),
        sa.Column("terms", _jsonb(), server_default="[]", nullable=False),
        sa.Column("origin", sa.Text(), server_default="system", nullable=False),
        sa.Column("edited_by", sa.Uuid(), nullable=True),
        sa.Column("edited_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("basis", sa.Text(), server_default="", nullable=False),
        sa.Column("checks", _jsonb(), server_default="{}", nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("origin IN ('system', 'person')", name="ck_chapter_digests_origin"),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["node_id"], ["outline_nodes.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["edited_by"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "uq_chapter_digests_node_live",
        "chapter_digests",
        ["node_id"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"),
        sqlite_where=sa.text("deleted_at IS NULL"),
    )
    op.create_index(
        "ix_chapter_digests_project_live",
        "chapter_digests",
        ["project_id"],
        postgresql_where=sa.text("deleted_at IS NULL"),
        sqlite_where=sa.text("deleted_at IS NULL"),
    )
    op.create_table(
        "chapter_digest_versions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("digest_id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("origin", sa.Text(), nullable=False),
        sa.Column("summary", sa.Text(), server_default="", nullable=False),
        sa.Column("terms", _jsonb(), server_default="[]", nullable=False),
        sa.Column("author_id", sa.Uuid(), nullable=True),
        sa.Column("run_id", sa.Uuid(), nullable=True),
        sa.Column("edit_session", sa.Text(), nullable=True),
        sa.Column("basis", sa.Text(), server_default="", nullable=False),
        sa.Column("checks", _jsonb(), server_default="{}", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("kind IN ('run', 'edit', 'restore')", name="ck_chapter_digest_versions_kind"),
        sa.CheckConstraint("origin IN ('system', 'person')", name="ck_chapter_digest_versions_origin"),
        sa.ForeignKeyConstraint(["digest_id"], ["chapter_digests.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["author_id"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_chapter_digest_versions_digest_created", "chapter_digest_versions", ["digest_id", "created_at"]
    )


def downgrade() -> None:
    op.drop_index("ix_chapter_digest_versions_digest_created", table_name="chapter_digest_versions")
    op.drop_table("chapter_digest_versions")
    op.drop_index("ix_chapter_digests_project_live", table_name="chapter_digests")
    op.drop_index("uq_chapter_digests_node_live", table_name="chapter_digests")
    op.drop_table("chapter_digests")
    op.drop_column("projects", "chapter_digests")
    if op.get_bind().dialect.name != "postgresql":
        return
    op.execute("DELETE FROM runs WHERE kind = 'digest'")
    op.execute("ALTER TYPE run_kind RENAME TO run_kind_old")
    op.execute("CREATE TYPE run_kind AS ENUM ('full', 'regenerate_section', 'export', 'plan', 'citation_check')")
    op.execute("ALTER TABLE runs ALTER COLUMN kind TYPE run_kind USING kind::text::run_kind")
    op.execute("DROP TYPE run_kind_old")
