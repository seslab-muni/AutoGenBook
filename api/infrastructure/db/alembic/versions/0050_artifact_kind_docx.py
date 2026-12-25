"""artifact_kind 'docx': the Word export

Revision ID: 0050_artifact_kind_docx
Revises: 0049_section_versions
Create Date: 2026-12-27 18:00:00.000000

Issue #364. Additive: a value of the `artifact_kind` enum for `<name>.docx`.
Downgrade files existing Word exports as `other` and rebuilds the enum without it.
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op


# revision identifiers, used by Alembic.
revision: str = '0050_artifact_kind_docx'
down_revision: Union[str, None] = '0049_section_versions'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_KINDS_BEFORE = (
    "markdown", "tex", "pdf", "structure_graph", "book_structure", "section", "section_review",
    "kb_sources", "run_meta", "llm_usage", "audit_report", "log", "bib", "markdown_bundle", "other",
)


def _is_postgres() -> bool:
    return op.get_bind().dialect.name == "postgresql"


def upgrade() -> None:
    if _is_postgres():
        op.execute("ALTER TYPE artifact_kind ADD VALUE IF NOT EXISTS 'docx'")


def downgrade() -> None:
    if not _is_postgres():
        return
    op.execute("UPDATE run_artifacts SET kind = 'other' WHERE kind = 'docx'")
    op.execute("ALTER TYPE artifact_kind RENAME TO artifact_kind_old")
    values = ", ".join(f"'{kind}'" for kind in _KINDS_BEFORE)
    op.execute(f"CREATE TYPE artifact_kind AS ENUM ({values})")
    op.execute(
        "ALTER TABLE run_artifacts ALTER COLUMN kind TYPE artifact_kind USING kind::text::artifact_kind"
    )
    op.execute("DROP TYPE artifact_kind_old")
