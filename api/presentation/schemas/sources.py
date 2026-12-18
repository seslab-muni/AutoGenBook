from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Annotated

from pydantic import AfterValidator, Field

from api.domain.models import File as FileDomain
from api.domain.models import Source as SourceDomain
from api.domain.models import SourceJob as SourceJobDomain
from api.domain.models import SourceJobStatus, SourceStatus, SourceType
from api.infrastructure.cli.book_command import kb_source_id
from api.presentation.schemas.common import BaseSchema

# A citation year a source might reasonably carry - four digits, and not
# absurdly far in the past or future. `SourceCreate`/`SourceUpdate` used to
# accept any string here (`year="banana"` included) with no validation at
# all (issue #61).
_MIN_YEAR = 1000
_MAX_YEAR_SLACK = 1  # allow next calendar year (forthcoming publications)


def _require_plausible_year(value: str) -> str:
    year = int(value)
    max_year = datetime.now(timezone.utc).year + _MAX_YEAR_SLACK
    if not (_MIN_YEAR <= year <= max_year):
        raise ValueError(f"must be between {_MIN_YEAR} and {max_year}")
    return value


SourceYear = Annotated[str, Field(pattern=r"^\d{4}$"), AfterValidator(_require_plausible_year)]


class SourceCreate(BaseSchema):
    file_id: uuid.UUID
    type: SourceType | None = None
    authors: str | None = None
    year: SourceYear | None = None
    doi: str | None = None
    url: str | None = None
    description: str | None = None


class SourceUpdate(BaseSchema):
    type: SourceType | None = None
    authors: str | None = None
    year: SourceYear | None = None
    doi: str | None = None
    url: str | None = None
    description: str | None = None


class SourceJobCreate(BaseSchema):
    kind: str = Field(min_length=1, max_length=64)


class SourceJob(BaseSchema):
    """An upload-time job of one kind on a source. `error` is the last failed
    attempt's message; it stays set while a retry is queued, which becomes due
    at `availableAt`."""

    id: uuid.UUID
    kind: str
    status: SourceJobStatus
    attempts: int
    max_attempts: int
    error: str | None = None
    available_at: datetime
    updated_at: datetime


class Source(BaseSchema):
    id: uuid.UUID
    file_id: uuid.UUID
    name: str
    size_bytes: int
    type: SourceType
    chunks_count: int | None = None
    status: SourceStatus
    upload_date: datetime
    authors: str | None = None
    year: str | None = None
    doi: str | None = None
    url: str | None = None
    description: str | None = None
    # The engine's KB source id: generated citation markers of this source
    # read `[kb_<kbSourceId>_...]`, and `[kb_<kbSourceId>]` cites it as a whole.
    kb_source_id: str
    jobs: list[SourceJob]


def source_job_to_schema(job: SourceJobDomain) -> SourceJob:
    return SourceJob(
        id=job.id,
        kind=job.kind,
        status=job.status,
        attempts=job.attempts,
        max_attempts=job.max_attempts,
        error=job.error,
        available_at=job.available_at,
        updated_at=job.updated_at,
    )


def source_to_schema(source: SourceDomain, file: FileDomain) -> Source:
    return Source(
        id=source.id,
        file_id=source.file_id,
        name=file.filename,
        size_bytes=file.size_bytes,
        type=source.source_type,
        chunks_count=source.chunks_count,
        status=source.status,
        upload_date=file.created_at,
        authors=source.authors,
        year=source.year,
        doi=source.doi,
        url=source.url,
        description=source.description,
        kb_source_id=kb_source_id(source.id, file.filename),
        jobs=[source_job_to_schema(job) for job in source.jobs],
    )
