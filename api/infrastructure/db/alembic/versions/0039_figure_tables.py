"""source_figures.table_rows/table_check; re-describe sources with table pictures

Revision ID: 0039_figure_tables
Revises: 0038_backfill_locator_counts
Create Date: 2026-12-20 18:00:00.000000

Issue #264: a figure the vision model classes as a table is rebuilt as a real
table when a check confirms every cell (`engine.figures.tables`). The rows
and the check are stored per figure (`table_rows`, `table_check`; empty: the
picture is printed). Sources mined before have table pictures without rows:
every live source of a live project with an active figure of kind `table`
gets one queued `figures` job (payload `{"backfill": "0039"}`), which mines
it again (from the miner's cache) and rebuilds its tables. A run does not
wait for it: the engine rebuilds tables it is handed without rows itself.
Idempotent (a source with a `figures` job of this backfill is skipped).
Timing as in 0036: the first job is due `_START_DELAY` after the upgrade,
while the previous workers are replaced, the rest `_SPACING` apart.
Downgrade removes the backfill jobs that have not started and the columns.
"""
from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = '0039_figure_tables'
down_revision: Union[str, None] = '0038_backfill_locator_counts'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

KIND = "figures"
_BACKFILL = {"backfill": "0039"}
# `SOURCE_JOB_MAX_ATTEMPTS`' default; the API stores the cap on each job it queues.
_MAX_ATTEMPTS = 3
_SPACING = timedelta(seconds=60)
# Longer than a worker rollout (prod: five replicas one at a time, bounded at 15 minutes).
_START_DELAY = timedelta(minutes=20)
_JSON = postgresql.JSONB().with_variant(sa.JSON(), "sqlite")

_sources = sa.table(
    "project_sources",
    sa.column("id", sa.Uuid()),
    sa.column("project_id", sa.Uuid()),
    sa.column("deleted_at", sa.DateTime(timezone=True)),
)
_projects = sa.table("projects", sa.column("id", sa.Uuid()), sa.column("deleted_at", sa.DateTime(timezone=True)))
_figures = sa.table(
    "source_figures",
    sa.column("source_id", sa.Uuid()),
    sa.column("kind", sa.Text()),
    sa.column("deleted_at", sa.DateTime(timezone=True)),
)
_jobs = sa.table(
    "source_jobs",
    sa.column("id", sa.Uuid()),
    sa.column("project_id", sa.Uuid()),
    sa.column("source_id", sa.Uuid()),
    sa.column("kind", sa.Text()),
    sa.column("status", sa.Text()),
    sa.column("payload", _JSON),
    sa.column("max_attempts", sa.Integer()),
    sa.column("attempts", sa.Integer()),
    sa.column("available_at", sa.DateTime(timezone=True)),
)


def upgrade() -> None:
    op.add_column("source_figures", sa.Column("table_rows", _JSON, nullable=False, server_default=sa.text("'[]'")))
    op.add_column("source_figures", sa.Column("table_check", sa.Text(), nullable=False, server_default=""))
    has_table = sa.select(_figures.c.source_id).where(
        _figures.c.source_id == _sources.c.id, _figures.c.kind == "table", _figures.c.deleted_at.is_(None)
    ).exists()
    queued = sa.select(_jobs.c.id).where(
        _jobs.c.source_id == _sources.c.id, _jobs.c.kind == KIND, _jobs.c.payload.contains(_BACKFILL)
    ).exists()
    bind = op.get_bind()
    now = bind.execute(sa.select(sa.func.now())).scalar_one()
    rows = bind.execute(
        sa.select(_sources.c.id, _sources.c.project_id)
        .join(_projects, _projects.c.id == _sources.c.project_id)
        .where(_sources.c.deleted_at.is_(None), _projects.c.deleted_at.is_(None), has_table, ~queued)
    ).all()
    if rows:
        op.bulk_insert(
            _jobs,
            [
                {
                    "id": uuid.uuid4(),
                    "project_id": project_id,
                    "source_id": source_id,
                    "kind": KIND,
                    "status": "queued",
                    "payload": _BACKFILL,
                    "max_attempts": _MAX_ATTEMPTS,
                    "available_at": now + _START_DELAY + index * _SPACING,
                }
                for index, (source_id, project_id) in enumerate(rows)
            ],
        )


def downgrade() -> None:
    op.execute(
        _jobs.delete().where(
            _jobs.c.kind == KIND,
            _jobs.c.status == "queued",
            _jobs.c.attempts == 0,
            _jobs.c.payload.contains(_BACKFILL),
        )
    )
    op.drop_column("source_figures", "table_check")
    op.drop_column("source_figures", "table_rows")
