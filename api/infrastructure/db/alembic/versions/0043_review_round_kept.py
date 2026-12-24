"""node_review_rounds.kept: whether the engine kept a revision round

Revision ID: 0043_review_round_kept
Revises: 0042_table_pictures_again
Create Date: 2026-12-25 01:00:00.000000

Issue #319: the engine undoes a revision round that leaves the section worse
than it found it (`section_revisions/<key>.json`: `"kept": false`); the text
stays the round's `before`. Rows from before this were all kept.
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '0043_review_round_kept'
down_revision: Union[str, None] = '0042_table_pictures_again'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "node_review_rounds",
        sa.Column("kept", sa.Boolean(), server_default=sa.true(), nullable=False),
    )


def downgrade() -> None:
    op.drop_column("node_review_rounds", "kept")
