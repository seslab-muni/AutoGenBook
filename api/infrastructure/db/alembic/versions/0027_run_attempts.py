"""runs.attempts: count worker claims so a crash-looping run fails

Revision ID: 0027_run_attempts
Revises: 0026_outline_version
Create Date: 2026-12-19 00:00:00.000000

Issue #179: `requeue_stale` handed a run whose worker died (e.g. OOM-killed)
back to the queue without limit, so a run that kills its worker every time
looped forever and showed as running. `SqlAlchemyRunQueue.claim` now counts
each claim here (a graceful release refunds it) and `GenerationService`
fails a run claimed more than `RUN_MAX_ATTEMPTS` times. Existing rows start
at 0.

"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '0027_run_attempts'
down_revision: Union[str, None] = '0026_outline_version'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("runs", sa.Column("attempts", sa.Integer(), server_default="0", nullable=False))


def downgrade() -> None:
    op.drop_column("runs", "attempts")
