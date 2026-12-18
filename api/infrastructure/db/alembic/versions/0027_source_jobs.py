"""source_jobs: durable upload-time background work per source

Revision ID: 0027_source_jobs
Revises: 0026_outline_version
Create Date: 2026-12-18 12:00:00.000000

Issue #175 (citations epic #177, phase 2): a generic queue of per-source jobs
(bibliography lookup first; figure mining and upload-time indexing later),
processed by the worker's source-job loop separately from generation runs.
`kind` is free text (handlers are registered in code); one active
(queued|running) job per (source, kind) is enforced by a partial unique index.

"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = '0027_source_jobs'
down_revision: Union[str, None] = '0026_outline_version'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_ACTIVE = sa.text("status IN ('queued', 'running')")
_QUEUED = sa.text("status = 'queued'")
_RUNNING = sa.text("status = 'running'")


def upgrade() -> None:
    op.create_table(
        "source_jobs",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("source_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column(
            "payload",
            postgresql.JSONB().with_variant(sa.JSON(), "sqlite"),
            server_default="{}",
            nullable=False,
        ),
        sa.Column("result", postgresql.JSONB().with_variant(sa.JSON(), "sqlite"), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("max_attempts", sa.Integer(), nullable=False),
        sa.Column("locked_by", sa.Text(), nullable=True),
        sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "available_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'succeeded', 'failed', 'cancelled')",
            name="ck_source_jobs_status",
        ),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["source_id"], ["project_sources.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "uq_source_jobs_source_kind_active",
        "source_jobs",
        ["source_id", "kind"],
        unique=True,
        postgresql_where=_ACTIVE,
        sqlite_where=_ACTIVE,
    )
    op.create_index(
        "ix_source_jobs_claim",
        "source_jobs",
        ["available_at"],
        postgresql_where=_QUEUED,
        sqlite_where=_QUEUED,
    )
    op.create_index(
        "ix_source_jobs_running_heartbeat",
        "source_jobs",
        ["heartbeat_at"],
        postgresql_where=_RUNNING,
        sqlite_where=_RUNNING,
    )
    op.create_index(
        "ix_source_jobs_source_kind_created", "source_jobs", ["source_id", "kind", "created_at"]
    )
    op.create_index("ix_source_jobs_project_id", "source_jobs", ["project_id"])


def downgrade() -> None:
    op.drop_index("ix_source_jobs_project_id", table_name="source_jobs")
    op.drop_index("ix_source_jobs_source_kind_created", table_name="source_jobs")
    op.drop_index("ix_source_jobs_running_heartbeat", table_name="source_jobs")
    op.drop_index("ix_source_jobs_claim", table_name="source_jobs")
    op.drop_index("uq_source_jobs_source_kind_active", table_name="source_jobs")
    op.drop_table("source_jobs")
