"""figure alt text: the text alternative of a figure in the book, drafted or confirmed

Revision ID: 0056_figure_alt_text
Revises: 0055_chapter_digests
Create Date: 2026-12-27 04:30:00.000000

Issue #459: `source_figures` gets its text alternative in the book (`alt_text`), its state
(`none` for every existing figure, `drafted`, `confirmed`), whether the system drafted it, and
who confirmed it last and when. Run kind `alt_text` drafts text alternatives of the figures the
book places (`--draft-alt-texts`). The downgrade drops the columns and removes those runs.
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0056_figure_alt_text"
down_revision: Union[str, None] = "0055_chapter_digests"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        with op.get_context().autocommit_block():
            op.execute("ALTER TYPE run_kind ADD VALUE IF NOT EXISTS 'alt_text'")
    with op.batch_alter_table("source_figures") as batch:
        batch.add_column(sa.Column("alt_text", sa.Text(), nullable=True))
        batch.add_column(sa.Column("alt_state", sa.Text(), server_default="none", nullable=False))
        batch.add_column(sa.Column("alt_drafted", sa.Boolean(), server_default=sa.false(), nullable=False))
        batch.add_column(sa.Column("alt_by", sa.Uuid(), nullable=True))
        batch.add_column(sa.Column("alt_at", sa.DateTime(timezone=True), nullable=True))
        batch.create_foreign_key("fk_source_figures_alt_by_users", "users", ["alt_by"], ["id"], ondelete="SET NULL")
        batch.create_check_constraint("ck_source_figures_alt_state", "alt_state IN ('none', 'drafted', 'confirmed')")


def downgrade() -> None:
    with op.batch_alter_table("source_figures") as batch:
        batch.drop_constraint("ck_source_figures_alt_state", type_="check")
        batch.drop_constraint("fk_source_figures_alt_by_users", type_="foreignkey")
        batch.drop_column("alt_at")
        batch.drop_column("alt_by")
        batch.drop_column("alt_drafted")
        batch.drop_column("alt_state")
        batch.drop_column("alt_text")
    if op.get_bind().dialect.name != "postgresql":
        return
    op.execute("DELETE FROM runs WHERE kind = 'alt_text'")
    op.execute("ALTER TYPE run_kind RENAME TO run_kind_old")
    op.execute(
        "CREATE TYPE run_kind AS ENUM ('full', 'regenerate_section', 'export', 'plan', 'citation_check', 'digest')"
    )
    op.execute("ALTER TABLE runs ALTER COLUMN kind TYPE run_kind USING kind::text::run_kind")
    op.execute("DROP TYPE run_kind_old")
