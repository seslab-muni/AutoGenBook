"""run_kind 'plan': outline proposals

Revision ID: 0032_run_kind_plan
Revises: 0031_project_citation_style
Create Date: 2026-12-19 12:00:00.000000

Issue #185: a `plan` run is the engine's `--plan-only`, an outline proposal
the author reviews as a draft before anything is written. The downgrade
removes the value again (and the plan runs with it - they hold no user data:
a proposal is never written to the outline unless the author applies it).
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op

revision: str = "0032_run_kind_plan"
down_revision: Union[str, None] = "0031_project_citation_style"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        with op.get_context().autocommit_block():
            op.execute("ALTER TYPE run_kind ADD VALUE IF NOT EXISTS 'plan'")


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    op.execute("DELETE FROM runs WHERE kind = 'plan'")
    op.execute("ALTER TYPE run_kind RENAME TO run_kind_old")
    op.execute("CREATE TYPE run_kind AS ENUM ('full', 'regenerate_section', 'export')")
    op.execute("ALTER TABLE runs ALTER COLUMN kind TYPE run_kind USING kind::text::run_kind")
    op.execute("DROP TYPE run_kind_old")
