"""section_versions: the history of a section's text

Revision ID: 0049_section_versions
Revises: 0048_access_requests
Create Date: 2026-12-27 12:00:00.000000

Issue #364. Additive: a table of its own. One row per text a section held, written in the same
transaction as the text: by a run's import (`run`), a person's save (`edit`, one row per person
and editing session - autosaves within it update the row), an accepted suggestion
(`suggestion`), a restore (`restore`), or the text a section had before its first recorded
change (`earlier`). `edit_session` is the editor instance whose saves an `edit` row folds. `author_id` is who wrote it (for a run: who started it), `restored_from` the
history entry a restore took its text from. Rows go with their node (cascade) only when it is
hard-deleted; a soft-deleted node keeps them. Downgrade drops the table.
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '0049_section_versions'
down_revision: Union[str, None] = '0048_access_requests'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "section_versions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("node_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("content_markdown", sa.Text(), nullable=False),
        sa.Column("author_id", sa.Uuid(), nullable=True),
        sa.Column("run_id", sa.Uuid(), nullable=True),
        sa.Column("suggestion_id", sa.Uuid(), nullable=True),
        sa.Column("restored_from", sa.Text(), nullable=True),
        sa.Column("edit_session", sa.Text(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "kind IN ('earlier', 'run', 'edit', 'suggestion', 'restore')",
            name="ck_section_versions_kind",
        ),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["node_id"], ["outline_nodes.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["author_id"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_section_versions_node_created",
        "section_versions",
        ["node_id", "created_at"],
        postgresql_where=sa.text("deleted_at IS NULL"),
        sqlite_where=sa.text("deleted_at IS NULL"),
    )


def downgrade() -> None:
    op.drop_index("ix_section_versions_node_created", table_name="section_versions")
    op.drop_table("section_versions")
