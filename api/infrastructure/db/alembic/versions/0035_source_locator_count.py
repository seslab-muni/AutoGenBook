"""project_sources.locator_count: pages (PDF) or slides (PPTX) of the file

Revision ID: 0035_source_locator_count
Revises: 0034_resolve_suggested_records
Create Date: 2026-12-19 23:00:00.000000

The `[@` citation picker checks a page (slide) number against it. The
bibliography job fills it when it reads the file; existing rows stay NULL
(unknown: the picker accepts any number and the engine cites a page the file
does not have without it, with a warning).
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '0035_source_locator_count'
down_revision: Union[str, None] = '0034_resolve_suggested_records'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("project_sources") as batch:
        batch.add_column(sa.Column("locator_count", sa.Integer(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("project_sources") as batch:
        batch.drop_column("locator_count")
