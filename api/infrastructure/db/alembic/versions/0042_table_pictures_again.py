"""re-describe sources whose table pictures were not rebuilt

Revision ID: 0042_table_pictures_again
Revises: 0041_review_rounds
Create Date: 2026-12-24 23:30:00.000000

Issue #333: two readings of a table picture are now compared as content
(quote and dash variants, a bullet, a hyphen broken across lines and digit
groups are no disagreement; a caption row read by one model is left out),
cells may be longer and a table with TeX math stays a picture
(`engine.figures.tables`). Every live source of a live project with an
active figure of kind `table` that has no rows (printed as its picture) gets
one queued `figures` job (payload `{"backfill": "0042"}`): it mines the source
again from the miner's cache and checks its table pictures again. The
readings are cached by image and model and the checks are not part of the
key, so a table read before costs no new model call. A table already rebuilt
keeps its rows. Idempotent (a source with a `figures` job of this backfill is
skipped), and a source with a `figures` job queued or running (an upload, a
0039 job not yet run) is left to that job: one active job per source and
kind (a job already running on a worker of the
previous release checks with the old rules; that source is checked again at
its next re-mine). Timing as in 0036/0039: the first job is due `_START_DELAY` after
the upgrade, while the previous workers are replaced, the rest `_SPACING`
apart. Downgrade removes the backfill jobs that have not started.
"""
from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = '0042_table_pictures_again'
down_revision: Union[str, None] = '0041_review_rounds'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

KIND = "figures"
_BACKFILL = {"backfill": "0042"}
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
    sa.column("table_rows", _JSON),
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
    table_picture = sa.select(_figures.c.source_id).where(
        _figures.c.source_id == _sources.c.id,
        _figures.c.kind == "table",
        sa.cast(_figures.c.table_rows, sa.Text()) == "[]",
        _figures.c.deleted_at.is_(None),
    ).exists()
    queued = sa.select(_jobs.c.id).where(
        _jobs.c.source_id == _sources.c.id,
        _jobs.c.kind == KIND,
        sa.or_(_jobs.c.payload.contains(_BACKFILL), _jobs.c.status.in_(("queued", "running"))),
    ).exists()
    bind = op.get_bind()
    now = bind.execute(sa.select(sa.func.now())).scalar_one()
    rows = bind.execute(
        sa.select(_sources.c.id, _sources.c.project_id)
        .join(_projects, _projects.c.id == _sources.c.project_id)
        .where(_sources.c.deleted_at.is_(None), _projects.c.deleted_at.is_(None), table_picture, ~queued)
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
