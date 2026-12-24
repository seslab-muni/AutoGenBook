"""book_index_state, book_passages, book_passage_vectors: search in the book

Revision ID: 0040_book_search
Revises: 0039_figure_tables
Create Date: 2026-12-21 12:00:00.000000

Issue #292: a passage index per project (`api.application.book_search`). The
worker's book-index loop builds it from the outline and keeps it current; it
needs no backfill job: a project without a `book_index_state` row is simply
due, and the loop (one worker replica at a time) takes projects most recently
edited first, with at most one embedding request in flight per deployment. Downgrade drops
the tables (derived data, rebuilt from the outline).
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = '0040_book_search'
down_revision: Union[str, None] = '0039_figure_tables'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_JSON = postgresql.JSONB().with_variant(sa.JSON(), "sqlite")


def upgrade() -> None:
    op.create_table(
        "book_index_state",
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("indexed_through", sa.DateTime(timezone=True), nullable=True),
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("dirty_since", sa.DateTime(timezone=True), nullable=True),
        sa.Column("bare_sections", _JSON, server_default="{}", nullable=False),
        sa.Column("version", sa.Integer(), server_default="0", nullable=False),
        sa.Column("embedded_model", sa.Text(), nullable=True),
        sa.Column("embed_note", sa.Text(), nullable=True),
        sa.Column("failures", sa.Integer(), server_default="0", nullable=False),
        sa.Column("retry_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("project_id"),
    )
    op.create_table(
        "book_passages",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("node_id", sa.Uuid(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("start", sa.Integer(), nullable=False),
        sa.Column("end", sa.Integer(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("heading", _JSON, nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("raw", sa.Text(), nullable=False),
        sa.Column("tokens", sa.Text(), nullable=False),
        sa.Column("digest", sa.Text(), nullable=False),
        sa.Column("node_digest", sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["node_id"], ["outline_nodes.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_book_passages_project_node", "book_passages", ["project_id", "node_id"])
    op.create_index("ix_book_passages_project_digest", "book_passages", ["project_id", "digest"])
    op.create_table(
        "book_passage_vectors",
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("model", sa.Text(), nullable=False),
        sa.Column("digest", sa.Text(), nullable=False),
        sa.Column("dims", sa.Integer(), nullable=False),
        sa.Column("vector", sa.LargeBinary(), nullable=False),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("project_id", "model", "digest"),
    )


def downgrade() -> None:
    op.drop_table("book_passage_vectors")
    op.drop_index("ix_book_passages_project_digest", table_name="book_passages")
    op.drop_index("ix_book_passages_project_node", table_name="book_passages")
    op.drop_table("book_passages")
    op.drop_table("book_index_state")
