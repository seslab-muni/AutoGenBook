"""library_entries (imported references that no source is yet)

Revision ID: 0051_library_entries
Revises: 0050_artifact_kind_docx
Create Date: 2026-12-28 18:00:00.000000

Issue #375. Additive: a table of its own. An entry of an imported reference library (BibTeX,
CSL-JSON, RIS) that matched no source of the project is kept here with its CSL-JSON record,
listed as "no file yet" and not citable; attaching a file makes it a source (`source_id`) and
soft-deletes the row. Downgrade drops the table.
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = '0051_library_entries'
down_revision: Union[str, None] = '0050_artifact_kind_docx'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_LIVE = "deleted_at IS NULL"


def upgrade() -> None:
    op.create_table(
        "library_entries",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("record", postgresql.JSONB().with_variant(sa.JSON(), "sqlite"), nullable=False),
        sa.Column("created_by", sa.Uuid(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("source_id", sa.Uuid(), sa.ForeignKey("project_sources.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index(
        "ix_library_entries_project_live",
        "library_entries",
        ["project_id"],
        postgresql_where=sa.text(_LIVE),
    )


def downgrade() -> None:
    op.drop_index("ix_library_entries_project_live", table_name="library_entries")
    op.drop_table("library_entries")
