"""drop outline_nodes.structure_locked

Revision ID: 0027_drop_structure_locked
Revises: 0026_outline_version
Create Date: 2026-12-18 13:00:00.000000

Issue #185: the per-node "structure locked" flag was never sent to the engine
(subdivision is decided per run by `RunOptions.allow_subdivision`), so the
toggle in the UI did nothing. The column goes with it; a downgrade recreates
it with the old default.
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0027_drop_structure_locked"
down_revision: Union[str, None] = "0026_outline_version"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.drop_column("outline_nodes", "structure_locked")


def downgrade() -> None:
    op.add_column(
        "outline_nodes",
        sa.Column("structure_locked", sa.Boolean(), nullable=False, server_default=sa.true()),
    )
