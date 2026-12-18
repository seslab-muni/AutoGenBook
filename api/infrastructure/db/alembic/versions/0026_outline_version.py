"""projects.outline_version: the outline's structural version (ETag)

Revision ID: 0026_outline_version
Revises: 0025_revision_jobs
Create Date: 2026-12-18 12:00:00.000000

Issue #185: every structural outline write (insert, delete, move, replace)
bumps it, so `PUT /outline` with `If-Match` replaces only the outline the
client loaded (an import draft, an undo) and fails with 412 otherwise.
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0026_outline_version"
down_revision: Union[str, None] = "0025_revision_jobs"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "projects",
        sa.Column("outline_version", sa.Integer(), nullable=False, server_default="0"),
    )


def downgrade() -> None:
    op.drop_column("projects", "outline_version")
