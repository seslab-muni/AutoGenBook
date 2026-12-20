"""projects.extended_reviews: the "Extended reviews" project setting

Revision ID: 0037_project_extended_reviews
Revises: 0036_backfill_figures_jobs
Create Date: 2026-12-20 12:00:00.000000

Issue #249: on, a section gets a second revision round whenever a major issue
is still open after the first (the engine's `--extended-reviews`); off (the
default, also for every existing project), only a critical issue or a major
grounding/citation issue earns one.
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0037_project_extended_reviews"
down_revision: Union[str, None] = "0036_backfill_figures_jobs"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "projects",
        sa.Column("extended_reviews", sa.Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade() -> None:
    op.drop_column("projects", "extended_reviews")
