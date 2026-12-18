"""projects.language: the book's output language

Revision ID: 0028_project_language
Revises: 0027_drop_structure_locked
Create Date: 2026-12-19 09:00:00.000000

Issue #185: a project names the language its book is written in (ISO 639-1),
rendered into the engine's spec; NULL for existing projects keeps the engine's
detection from the spec text.
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0028_project_language"
down_revision: Union[str, None] = "0027_drop_structure_locked"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("projects", sa.Column("language", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("projects", "language")
