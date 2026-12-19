"""projects.citation_style: the CSL style a project's citations render in

Revision ID: 0031_project_citation_style
Revises: 0030_source_bibliography
Create Date: 2026-12-19 18:00:00.000000

Issue #176 (citations epic #177, phase 3): a CSL style id shipped in
`engine/styles/` (`engine.assemble.styles`); NULL keeps the engine's default
for the book's language.
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0031_project_citation_style"
down_revision: Union[str, None] = "0030_source_bibliography"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("projects", sa.Column("citation_style", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("projects", "citation_style")
