"""source_jobs: a `figures` job for every source uploaded before figures existed

Revision ID: 0036_backfill_figures_jobs
Revises: 0035_source_locator_count
Create Date: 2026-12-19 23:30:00.000000

Close-out item 4e: migration 0033 added figure mining for new uploads only, so
sources uploaded before it have no figures. Every live source of a live
project whose file the miner reads and that has never had a `figures` job gets
one queued job - idempotent (a source with any `figures` job, finished or
not, is skipped, so running it again queues nothing). The worker mines them
one at a time (`SOURCE_JOB_CONCURRENCY`), each with its vision-description
calls, like an upload. Downgrade removes the queued jobs this migration made
that have not started.
"""
from __future__ import annotations

import uuid
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '0036_backfill_figures_jobs'
down_revision: Union[str, None] = '0035_source_locator_count'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

KIND = "figures"
_BACKFILL = {"backfill": "0036"}
# `engine.figures.mine.SUPPORTED_EXTS`, frozen as of this revision.
_EXTENSIONS = (".pdf", ".pptx", ".docx", ".png", ".jpg", ".jpeg", ".webp", ".gif", ".tif", ".tiff", ".bmp")
# `SOURCE_JOB_MAX_ATTEMPTS`' default; the API stores the cap on each job it queues.
_MAX_ATTEMPTS = 3

_sources = sa.table(
    "project_sources",
    sa.column("id", sa.Uuid()),
    sa.column("project_id", sa.Uuid()),
    sa.column("file_id", sa.Uuid()),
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
    sa.column("payload", sa.JSON()),
    sa.column("max_attempts", sa.Integer()),
    sa.column("attempts", sa.Integer()),
)


def upgrade() -> None:
    filename = sa.func.lower(_files.c.filename)
    any_figures_job = sa.select(_jobs.c.id).where(_jobs.c.source_id == _sources.c.id, _jobs.c.kind == KIND).exists()
    rows = op.get_bind().execute(
        sa.select(_sources.c.id, _sources.c.project_id)
        .join(_projects, _projects.c.id == _sources.c.project_id)
        .join(_files, _files.c.id == _sources.c.file_id)
        .where(
            _sources.c.deleted_at.is_(None),
            _projects.c.deleted_at.is_(None),
            sa.or_(*(filename.like(f"%{ext}") for ext in _EXTENSIONS)),
            ~any_figures_job,
        )
    ).all()
    if rows:
        # `available_at`/`created_at`/`updated_at` take their server defaults (now).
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
                }
                for source_id, project_id in rows
            ],
        )


def downgrade() -> None:
    op.execute(
        _jobs.delete().where(
            _jobs.c.kind == KIND,
            _jobs.c.status == "queued",
            _jobs.c.attempts == 0,
            sa.cast(_jobs.c.payload, sa.Text).like('%"backfill"%'),
        )
    )
