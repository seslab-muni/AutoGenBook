"""project_sources: bibliographic record (CSL-JSON) per source

Revision ID: 0030_source_bibliography
Revises: 0029_project_language
Create Date: 2026-12-19 12:00:00.000000

Issue #175 (citations epic #177, phase 2): `bib_record` (one CSL-JSON item),
`bib_status` (verified|suggested|manual|missing), `bib_source` and
`bib_resolved_at` on `project_sources`. Every existing source starts
`missing`, and every live source with a file the resolver reads gets a queued
`bibliography` source job, so the worker resolves the backlog like new uploads.
Downgrade drops the columns and the `bibliography` jobs (nothing else runs them).

"""
from __future__ import annotations

import uuid
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = '0030_source_bibliography'
down_revision: Union[str, None] = '0029_project_language'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

KIND = "bibliography"
# `engine.retrieval.extract.SUPPORTED_EXTS`, frozen as of this revision.
_EXTENSIONS = (".pdf", ".docx", ".pptx", ".md", ".txt")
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
    sa.column("max_attempts", sa.Integer()),
)


def upgrade() -> None:
    with op.batch_alter_table("project_sources") as batch:
        batch.add_column(
            sa.Column("bib_record", postgresql.JSONB().with_variant(sa.JSON(), "sqlite"), nullable=True)
        )
        batch.add_column(sa.Column("bib_status", sa.Text(), server_default="missing", nullable=False))
        batch.add_column(sa.Column("bib_source", sa.Text(), nullable=True))
        batch.add_column(sa.Column("bib_resolved_at", sa.DateTime(timezone=True), nullable=True))
        batch.create_check_constraint(
            "ck_project_sources_bib_status",
            "bib_status IN ('verified', 'suggested', 'manual', 'missing')",
        )

    filename = sa.func.lower(_files.c.filename)
    live = op.get_bind().execute(
        sa.select(_sources.c.id, _sources.c.project_id)
        .join(_projects, _projects.c.id == _sources.c.project_id)
        .join(_files, _files.c.id == _sources.c.file_id)
        .where(
            _sources.c.deleted_at.is_(None),
            _projects.c.deleted_at.is_(None),
            sa.or_(*(filename.like(f"%{ext}") for ext in _EXTENSIONS)),
        )
    ).all()
    if live:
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
                    "max_attempts": _MAX_ATTEMPTS,
                }
                for source_id, project_id in live
            ],
        )


def downgrade() -> None:
    op.execute(_jobs.delete().where(_jobs.c.kind == KIND))
    with op.batch_alter_table("project_sources") as batch:
        batch.drop_constraint("ck_project_sources_bib_status", type_="check")
        batch.drop_column("bib_resolved_at")
        batch.drop_column("bib_source")
        batch.drop_column("bib_status")
        batch.drop_column("bib_record")
