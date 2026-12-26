"""projects.ai_statement: exports close with a statement of how AI was used

Revision ID: 0054_project_ai_statement
Revises: 0053_run_kind_citation_check
Create Date: 2026-12-29 12:00:00.000000

Issue #384: on, an export of the project's current text closes with a statement (Czech or
English) of how AI was used, written from the section history; off (the default, also for
every existing project), no statement. An index on `section_versions.project_id` (live rows)
serves the record that statement is written from.
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0054_project_ai_statement"
down_revision: Union[str, None] = "0053_run_kind_citation_check"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "projects",
        sa.Column("ai_statement", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    # The record reads a project's versions at once.
    op.create_index(
        "ix_section_versions_project_live",
        "section_versions",
        ["project_id"],
        postgresql_where=sa.text("deleted_at IS NULL"),
        sqlite_where=sa.text("deleted_at IS NULL"),
    )


def downgrade() -> None:
    op.drop_index("ix_section_versions_project_live", table_name="section_versions")
    op.drop_column("projects", "ai_statement")
