"""node_review_rounds: what each revision round of a section did

Revision ID: 0040_review_rounds
Revises: 0039_figure_tables
Create Date: 2026-12-24 20:00:00.000000

Issue #310: the engine writes `out/section_revisions/<key>.json` (one entry
per revision round: the text before and after it, each reviewer issue's
outcome from the verifier). The graph import stores it here, one row per
round, replaced wholesale (the old rows soft-deleted) whenever a run reviews
the section again. Sections reviewed before this have no rows.
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = '0040_review_rounds'
down_revision: Union[str, None] = '0039_figure_tables'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_JSON = postgresql.JSONB().with_variant(sa.JSON(), "sqlite")


def upgrade() -> None:
    op.create_table(
        "node_review_rounds",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("node_id", sa.Uuid(), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=True),
        sa.Column("round", sa.Integer(), nullable=False),
        sa.Column("before_markdown", sa.Text(), server_default="", nullable=False),
        sa.Column("after_markdown", sa.Text(), server_default="", nullable=False),
        sa.Column("summary", sa.Text(), server_default="", nullable=False),
        sa.Column("issues", _JSON, server_default="[]", nullable=False),
        sa.Column("new_issues", _JSON, server_default="[]", nullable=False),
        sa.Column("hunks", _JSON, server_default="[]", nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["node_id"], ["outline_nodes.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    # One live row per round of a node: two imports racing cannot both add it.
    op.create_index(
        "uq_node_review_rounds_node_round_active",
        "node_review_rounds",
        ["node_id", "round"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"),
        sqlite_where=sa.text("deleted_at IS NULL"),
    )


def downgrade() -> None:
    op.drop_index("uq_node_review_rounds_node_round_active", table_name="node_review_rounds")
    op.drop_table("node_review_rounds")
