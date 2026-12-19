"""project_sources: resolve every `suggested` record again

Revision ID: 0034_resolve_suggested_records
Revises: 0033_source_figures
Create Date: 2026-12-19 21:00:00.000000

Issue #241: a book now cites a `suggested` record by its file name until the
user confirms it, the resolver no longer suggests an LLM record that names no
author, and a title-search hit whose DOI record agrees on title, first author
and printed year is `verified`. An LLM suggestion that names nobody is
cleared to `missing` here (a job never replaces a record with none), and every
live `suggested` source gets a queued `bibliography` job (unless one is
active), so the worker applies the new rules to the backlog: crossref/openalex
suggestions that agree on title, first author and year become `verified`.
`manual` and `verified` records are never touched. The jobs become due
`_START_DELAY` after the upgrade: `api` applies it on start, while the previous
workers, which would run them with the old rules, are still being replaced.

Downgrade is a no-op: the queued jobs are ordinary re-resolutions that the
previous code runs just as well, and a cleared nameless guess is what the
previous resolver would suggest again on its next lookup.
"""
from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '0034_resolve_suggested_records'
down_revision: Union[str, None] = '0033_source_figures'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

KIND = "bibliography"
# `SOURCE_JOB_MAX_ATTEMPTS`' default; the API stores the cap on each job it queues.
_MAX_ATTEMPTS = 3
# Longer than a worker rollout (prod: five replicas one at a time, bounded at 15 minutes).
_START_DELAY = timedelta(minutes=20)

_sources = sa.table(
    "project_sources",
    sa.column("id", sa.Uuid()),
    sa.column("project_id", sa.Uuid()),
    sa.column("bib_status", sa.Text()),
    sa.column("bib_source", sa.Text()),
    sa.column("bib_record", sa.JSON()),
    sa.column("bib_resolved_at", sa.DateTime(timezone=True)),
    sa.column("deleted_at", sa.DateTime(timezone=True)),
)
_projects = sa.table("projects", sa.column("id", sa.Uuid()), sa.column("deleted_at", sa.DateTime(timezone=True)))
_jobs = sa.table(
    "source_jobs",
    sa.column("id", sa.Uuid()),
    sa.column("project_id", sa.Uuid()),
    sa.column("source_id", sa.Uuid()),
    sa.column("kind", sa.Text()),
    sa.column("status", sa.Text()),
    sa.column("max_attempts", sa.Integer()),
    sa.column("available_at", sa.DateTime(timezone=True)),
)


def _names_someone(record: object) -> bool:
    return isinstance(record, dict) and any(record.get(var) for var in ("author", "editor"))


def upgrade() -> None:
    bind = op.get_bind()
    guesses = bind.execute(
        sa.select(_sources.c.id, _sources.c.bib_record).where(
            _sources.c.bib_status == "suggested", _sources.c.bib_source == "llm"
        )
    ).all()
    nameless = [source_id for source_id, record in guesses if not _names_someone(record)]
    if nameless:
        bind.execute(
            _sources.update()
            .where(_sources.c.id.in_(nameless))
            .values(bib_status="missing", bib_record=sa.null(), bib_source=None, bib_resolved_at=None)
        )
    active = (
        sa.select(_jobs.c.id)
        .where(_jobs.c.source_id == _sources.c.id, _jobs.c.kind == KIND, _jobs.c.status.in_(("queued", "running")))
        .exists()
    )
    rows = bind.execute(
        sa.select(_sources.c.id, _sources.c.project_id)
        .join(_projects, _projects.c.id == _sources.c.project_id)
        .where(
            _sources.c.bib_status == "suggested",
            _sources.c.deleted_at.is_(None),
            _projects.c.deleted_at.is_(None),
            ~active,
        )
    ).all()
    if rows:
        due = bind.execute(sa.select(sa.func.now())).scalar_one() + _START_DELAY
        # `created_at`/`updated_at` take their server defaults (now).
        op.bulk_insert(
            _jobs,
            [
                {
                    "id": uuid.uuid4(),
                    "project_id": project_id,
                    "source_id": source_id,
                    "kind": KIND,
                    "status": "queued",
                    "max_attempts": _MAX_ATTEMPTS,
                    "available_at": due,
                }
                for source_id, project_id in rows
            ],
        )


def downgrade() -> None:
    pass
