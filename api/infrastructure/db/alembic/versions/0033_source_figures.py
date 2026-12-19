"""source_figures, project_sources.own_work, image sources, markdown bundles

Revision ID: 0033_source_figures
Revises: 0032_run_kind_plan
Create Date: 2026-12-19 12:00:00.000000

Issue #187 (figures, phase 4): figures mined from sources at upload time by
the `figures` source job, one row per figure (soft-deleted, unique per active
source and engine figure id); `own_work` on sources (their figures get no
credit line); `image` sources (pictures uploaded as sources); and the
`markdown_bundle` artifact kind (`<name>.zip`, the Markdown with `figures/`).

Postgres cannot drop an enum value, so the downgrade rebuilds both enum types
after mapping the new values to old ones (`image` -> `notes`,
`markdown_bundle` -> `other`).
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = '0033_source_figures'
down_revision: Union[str, None] = '0032_run_kind_plan'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_ACTIVE = sa.text("deleted_at IS NULL")

_SOURCE_TYPES_BEFORE = (
    "pdf", "doc", "ppt", "md", "txt", "slides", "arxiv", "notes", "bibtex", "latex", "url",
    "book", "dataset",
)
_ARTIFACT_KINDS_BEFORE = (
    "markdown", "tex", "pdf", "structure_graph", "book_structure", "section", "section_review",
    "kb_sources", "run_meta", "llm_usage", "audit_report", "log", "bib", "other",
)


def _is_postgres() -> bool:
    return op.get_bind().dialect.name == "postgresql"


def upgrade() -> None:
    if _is_postgres():
        # Allowed inside the migration's transaction (Postgres >= 12) as long
        # as nothing in the same transaction uses the new values.
        op.execute("ALTER TYPE source_type ADD VALUE IF NOT EXISTS 'image'")
        op.execute("ALTER TYPE artifact_kind ADD VALUE IF NOT EXISTS 'markdown_bundle'")

    op.add_column(
        "project_sources",
        sa.Column("own_work", sa.Boolean(), server_default=sa.false(), nullable=False),
    )

    op.create_table(
        "source_figures",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("source_id", sa.Uuid(), nullable=False),
        sa.Column("figure_key", sa.Text(), nullable=False),
        sa.Column("locator", sa.Text(), nullable=False),
        sa.Column("number", sa.Integer(), nullable=True),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("label", sa.Text(), server_default="", nullable=False),
        sa.Column("caption_original", sa.Text(), server_default="", nullable=False),
        sa.Column("caption", sa.Text(), nullable=True),
        sa.Column("context", sa.Text(), server_default="", nullable=False),
        sa.Column("description", sa.Text(), server_default="", nullable=False),
        sa.Column("kind", sa.Text(), server_default="", nullable=False),
        sa.Column("origin", sa.Text(), nullable=False),
        sa.Column("width", sa.Integer(), nullable=False),
        sa.Column("height", sa.Integer(), nullable=False),
        sa.Column("sha256", sa.CHAR(64), nullable=False),
        sa.Column("phash", sa.Text(), nullable=False),
        sa.Column("confidence", sa.Float(), nullable=False),
        sa.Column("mined_excluded", sa.Boolean(), nullable=False),
        sa.Column("mined_exclude_reason", sa.Text(), nullable=True),
        sa.Column("user_excluded", sa.Boolean(), nullable=True),
        sa.Column("bbox", postgresql.JSONB().with_variant(sa.JSON(), "sqlite"), nullable=True),
        sa.Column("storage_key", sa.Text(), nullable=False),
        sa.Column("thumb_storage_key", sa.Text(), nullable=False),
        sa.Column("source_sha256", sa.CHAR(64), nullable=False),
        sa.Column("miner", sa.Text(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["source_id"], ["project_sources.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "uq_source_figures_source_key_active",
        "source_figures",
        ["source_id", "figure_key"],
        unique=True,
        postgresql_where=_ACTIVE,
        sqlite_where=_ACTIVE,
    )
    op.create_index(
        "ix_source_figures_project_key", "source_figures", ["project_id", "figure_key"]
    )
    op.create_index("ix_source_figures_source_id", "source_figures", ["source_id"])


def _rebuild_enum(type_name: str, table: str, column: str, values: Sequence[str]) -> None:
    listed = ", ".join(f"'{value}'" for value in values)
    op.execute(f"ALTER TYPE {type_name} RENAME TO {type_name}_old")
    op.execute(f"CREATE TYPE {type_name} AS ENUM ({listed})")
    op.execute(
        f"ALTER TABLE {table} ALTER COLUMN {column} TYPE {type_name} "
        f"USING {column}::text::{type_name}"
    )
    op.execute(f"DROP TYPE {type_name}_old")


def downgrade() -> None:
    op.drop_index("ix_source_figures_source_id", table_name="source_figures")
    op.drop_index("ix_source_figures_project_key", table_name="source_figures")
    op.drop_index("uq_source_figures_source_key_active", table_name="source_figures")
    op.drop_table("source_figures")
    op.drop_column("project_sources", "own_work")
    if _is_postgres():
        op.execute("UPDATE project_sources SET source_type = 'notes' WHERE source_type = 'image'")
        op.execute("UPDATE run_artifacts SET kind = 'other' WHERE kind = 'markdown_bundle'")
        _rebuild_enum("source_type", "project_sources", "source_type", _SOURCE_TYPES_BEFORE)
        _rebuild_enum("artifact_kind", "run_artifacts", "kind", _ARTIFACT_KINDS_BEFORE)
