"""run_kind 'citation_check': the citation check of sections as they stand

Revision ID: 0051_run_kind_citation_check
Revises: 0050_artifact_kind_docx
Create Date: 2026-12-26 12:00:00.000000

Issue #386 (A4): a `citation_check` run is the engine's `--check-citations`
on the last run's work directory, with the sections' current text: it writes
back only the citations' evidence and the check's review cards. The downgrade
removes the value again (and those runs with it: what they wrote back stays,
it is the evidence and the cards of the text as it stood).
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op

revision: str = "0051_run_kind_citation_check"
down_revision: Union[str, None] = "0050_artifact_kind_docx"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        with op.get_context().autocommit_block():
            op.execute("ALTER TYPE run_kind ADD VALUE IF NOT EXISTS 'citation_check'")


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    op.execute("DELETE FROM runs WHERE kind = 'citation_check'")
    op.execute("ALTER TYPE run_kind RENAME TO run_kind_old")
    op.execute("CREATE TYPE run_kind AS ENUM ('full', 'regenerate_section', 'export', 'plan')")
    op.execute("ALTER TABLE runs ALTER COLUMN kind TYPE run_kind USING kind::text::run_kind")
    op.execute("DROP TYPE run_kind_old")
