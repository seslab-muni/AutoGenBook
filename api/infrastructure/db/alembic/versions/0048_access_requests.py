"""access_requests (people asking for an account from the public page)

Revision ID: 0048_access_requests
Revises: 0047_accounts
Create Date: 2026-12-26 12:00:00.000000

Issue #355. Additive: a table of its own. A request is `new` until an administrator approves
it (an account is created, `user_id`) or dismisses it (`decided_at`, `decided_by`). At most one
`new` row per address (`uq_access_requests_new_email`): repeated requests collapse into it.
Name, address and the optional note are plain text. `source` is a keyed hash of the sender's
network (its IPv4 address or IPv6 /64), never the address itself: it caps how many requests
one sender may have waiting. Downgrade drops the table.
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '0048_access_requests'
down_revision: Union[str, None] = '0047_accounts'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_NEW = "status = 'new'"


def upgrade() -> None:
    op.create_table(
        "access_requests",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("email", sa.Text(), nullable=False),
        sa.Column("display_name", sa.Text(), nullable=False),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("decided_by", sa.Uuid(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("source", sa.Text(), nullable=True),
        sa.CheckConstraint("status IN ('new', 'approved', 'dismissed')", name="ck_access_requests_status"),
        sa.CheckConstraint("(status = 'new') = (decided_at IS NULL)", name="ck_access_requests_decided"),
    )
    op.create_index(
        "uq_access_requests_new_email",
        "access_requests",
        ["email"],
        unique=True,
        postgresql_where=sa.text(_NEW),
    )
    op.create_index("ix_access_requests_created_at", "access_requests", ["created_at"])
    op.create_index("ix_access_requests_new_source", "access_requests", ["source"], postgresql_where=sa.text(_NEW))


def downgrade() -> None:
    op.drop_index("ix_access_requests_new_source", table_name="access_requests")
    op.drop_index("ix_access_requests_created_at", table_name="access_requests")
    op.drop_index("uq_access_requests_new_email", table_name="access_requests")
    op.drop_table("access_requests")
