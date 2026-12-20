"""project_sources.locator_count: count the pages of sources uploaded before 0035

Revision ID: 0038_backfill_locator_counts
Revises: 0037_project_extended_reviews
Create Date: 2026-12-20 11:30:00.000000

Migration 0035 added `locator_count`, which only a `bibliography` job filled,
so older sources have NULL and the citation picker cannot refuse a page the
file does not have. For every live source of a live project with NULL:

* a format without pages (DOCX, Markdown, text) gets 0 here, in SQL, as the
  bibliography job records it;
* a PDF or PPTX gets one queued `locators` job (payload `{"backfill": "0038"}`)
  that counts its pages or slides - nothing else: no look-up, no model call,
  the bibliographic record and status stay as they are.

Idempotent (a source with any `locators` job is skipped; the counted ones
are no longer NULL). Timing as in 0036: the first job is due `_START_DELAY`
after the upgrade, while the previous workers (which do not know the kind and
leave it alone) are replaced, the rest `_SPACING` apart. Downgrade removes the
backfill jobs that have not started; the zeros stay (the column is dropped by
0035's downgrade).
"""
from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = '0038_backfill_locator_counts'
down_revision: Union[str, None] = '0037_project_extended_reviews'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

KIND = "locators"
_BACKFILL = {"backfill": "0038"}
# `api.application.bibliography._PAGED`, and the other formats it reads, frozen as of this revision.
_PAGED = (".pdf", ".pptx")
_UNPAGED = (".docx", ".md", ".txt")
# `SOURCE_JOB_MAX_ATTEMPTS`' default; the API stores the cap on each job it queues.
_MAX_ATTEMPTS = 3
_SPACING = timedelta(seconds=2)
# Longer than a worker rollout (prod: five replicas one at a time, bounded at 15 minutes).
_START_DELAY = timedelta(minutes=20)

_sources = sa.table(
    "project_sources",
    sa.column("id", sa.Uuid()),
    sa.column("project_id", sa.Uuid()),
    sa.column("file_id", sa.Uuid()),
    sa.column("locator_count", sa.Integer()),
    sa.column("deleted_at", sa.DateTime(timezone=True)),
)
_projects = sa.table("projects", sa.column("id", sa.Uuid()), sa.column("deleted_at", sa.DateTime(timezone=True)))
_files = sa.table("files", sa.column("id", sa.Uuid()), sa.column("filename", sa.Text()))
_jobs = sa.table(
    "source_jobs",
    sa.column("id", sa.Uuid()),
    sa.column("project_id", sa.Uuid()),
    sa.column("source_id", sa.Uuid()),
    sa.column("kind", sa.Text()),
    sa.column("status", sa.Text()),
    sa.column("payload", postgresql.JSONB().with_variant(sa.JSON(), "sqlite")),
    sa.column("max_attempts", sa.Integer()),
    sa.column("attempts", sa.Integer()),
    sa.column("available_at", sa.DateTime(timezone=True)),
)


def _live_uncounted(extensions: tuple[str, ...]) -> sa.ColumnElement[bool]:
    """Live sources of live projects, NULL count, whose file name ends in one of `extensions`."""
    filename = sa.func.lower(_files.c.filename)
    named = sa.select(_files.c.id).where(sa.or_(*(filename.like(f"%{ext}") for ext in extensions)))
    live_projects = sa.select(_projects.c.id).where(_projects.c.deleted_at.is_(None))
    return sa.and_(
        _sources.c.deleted_at.is_(None),
        _sources.c.locator_count.is_(None),
        _sources.c.file_id.in_(named),
        _sources.c.project_id.in_(live_projects),
    )


def upgrade() -> None:
    bind = op.get_bind()
    bind.execute(_sources.update().where(_live_uncounted(_UNPAGED)).values(locator_count=0))
    any_job = sa.select(_jobs.c.id).where(_jobs.c.source_id == _sources.c.id, _jobs.c.kind == KIND).exists()
    now = bind.execute(sa.select(sa.func.now())).scalar_one()
    rows = bind.execute(
        sa.select(_sources.c.id, _sources.c.project_id)
        .where(_live_uncounted(_PAGED), ~any_job)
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
