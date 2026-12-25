"""notifications (what a person should learn in the app)

Revision ID: 0051_notifications
Revises: 0050_artifact_kind_docx
Create Date: 2026-12-28 12:00:00.000000

Issue #383. Additive: a table of its own, one row per recipient. The subject ids are
`SET NULL` when their row goes (a hard-deleted project, section, comment or run): such a line
is no longer listed, and pruning removes it. Downgrade drops the table.
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = '0051_notifications'
down_revision: Union[str, None] = '0050_artifact_kind_docx'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_SUBJECTS = ("project_id", "actor_id", "node_id", "comment_id", "run_id")
_KINDS = (
    "kind IN ('run_succeeded', 'run_failed', 'member_added', 'role_changed', 'member_removed', "
    "'comment_reply', 'section_comment', 'suggestion_pending', 'invite_accepted')"
)


def upgrade() -> None:
    op.create_table(
        "notifications",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("projects.id", ondelete="SET NULL"), nullable=True),
        sa.Column("actor_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("node_id", sa.Uuid(), sa.ForeignKey("outline_nodes.id", ondelete="SET NULL"), nullable=True),
        sa.Column("comment_id", sa.Uuid(), sa.ForeignKey("node_comments.id", ondelete="SET NULL"), nullable=True),
        sa.Column("run_id", sa.Uuid(), sa.ForeignKey("runs.id", ondelete="SET NULL"), nullable=True),
        sa.Column(
            "payload",
            postgresql.JSONB().with_variant(sa.JSON(), "sqlite"),
            server_default=sa.text("'{}'"),
            nullable=False,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("read_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(_KINDS, name="ck_notifications_kind"),
    )
    op.create_index("ix_notifications_user_created", "notifications", ["user_id", "created_at"])
    op.create_index("ix_notifications_created_at", "notifications", ["created_at"])
    # Deleting a project, section, comment, run or account sets these to NULL.
    for column in _SUBJECTS:
        op.create_index(f"ix_notifications_{column}", "notifications", [column])


def downgrade() -> None:
    for column in _SUBJECTS:
        op.drop_index(f"ix_notifications_{column}", table_name="notifications")
    op.drop_index("ix_notifications_created_at", table_name="notifications")
    op.drop_index("ix_notifications_user_created", table_name="notifications")
    op.drop_table("notifications")
