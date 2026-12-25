"""users.is_admin and account_tokens (one-time links: invites, password links)

Revision ID: 0047_accounts
Revises: 0046_project_owner_required
Create Date: 2026-12-25 22:00:00.000000

Issue #348 (phase 2 of #341). Additive:

* `users.is_admin` (NOT NULL, default false): who sees the accounts screen and may
  call `/api/v1/admin/...`. Granted only with `python -m api.scripts.users set-admin`.
* `account_tokens`: one-time links an admin or a project owner hands over by hand
  (there is no mail). `kind` is `password` (sets a password; `user_id`) or `invite`
  (joins a project with a role; `project_id`, `role`, and the e-mail it is for). Only
  the SHA-256 of the token is stored. A token is used at most once (`used_at`), expires
  (`expires_at`) and can be revoked (`revoked_at`); rows are never deleted.

No data changes; no existing account becomes an admin. Downgrade drops both.
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '0047_accounts'
down_revision: Union[str, None] = '0046_project_owner_required'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_PENDING = "used_at IS NULL AND revoked_at IS NULL"


def upgrade() -> None:
    # Every request reads `users`: give up early rather than queue them (the pod retries).
    op.execute("SET LOCAL lock_timeout = '3s'")
    op.add_column("users", sa.Column("is_admin", sa.Boolean(), server_default=sa.false(), nullable=False))
    op.create_table(
        "account_tokens",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("token_hash", sa.Text(), nullable=False),
        sa.Column("email", sa.Text(), nullable=False),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=True),
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=True),
        sa.Column("role", sa.Text(), nullable=True),
        sa.Column("created_by", sa.Uuid(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "(kind = 'password' AND user_id IS NOT NULL AND project_id IS NULL AND role IS NULL)"
            " OR (kind = 'invite' AND project_id IS NOT NULL"
            " AND role IN ('editor', 'reviewer', 'reader'))",
            name="ck_account_tokens_kind",
        ),
    )
    op.create_index("uq_account_tokens_token_hash", "account_tokens", ["token_hash"], unique=True)
    op.create_index(
        "ix_account_tokens_project_pending",
        "account_tokens",
        ["project_id"],
        postgresql_where=sa.text(_PENDING),
    )
    op.create_index(
        "ix_account_tokens_user_pending",
        "account_tokens",
        ["user_id"],
        postgresql_where=sa.text(_PENDING),
    )


def downgrade() -> None:
    op.drop_index("ix_account_tokens_user_pending", table_name="account_tokens")
    op.drop_index("ix_account_tokens_project_pending", table_name="account_tokens")
    op.drop_index("uq_account_tokens_token_hash", table_name="account_tokens")
    op.drop_table("account_tokens")
    op.drop_column("users", "is_admin")
