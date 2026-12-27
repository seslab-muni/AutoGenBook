from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Annotated, Any, Literal, get_args

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from api.domain.models import File as FileDomain
from api.domain.models import Source as SourceDomain
from api.domain.models import SourceJob as SourceJobDomain
from api.domain.models import BibStatus, SourceJobStatus, SourceStatus, SourceType
from api.infrastructure.cli.book_command import kb_source_id
from api.presentation.schemas.common import BaseSchema
from engine.bibliography.csl import CSL_TYPES, MAX_ITEM_BYTES, MAX_NAMES, MAX_TEXT_CHARS, item_bytes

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


# ---------------------------------------------------------------- CSL-JSON
# One bibliographic record per source is a CSL-JSON item
# (https://citeproc-js.readthedocs.io/en/latest/csl-json/markup.html). The
# common variables are typed; any other CSL variable is accepted too and kept
# when the engine knows it (`engine.bibliography.csl.normalize_item`, which
# every stored record goes through). Keys are CSL's own (`container-title`,
# `DOI`), not camelCase.
CslType = Literal[tuple(sorted(CSL_TYPES))]  # type: ignore[valid-type]
# The engine's own bounds (`normalize_item`), so a resolved record always
# round-trips through `PATCH`.
MAX_CSL_RECORD_BYTES = MAX_ITEM_BYTES
MAX_CSL_NAMES = MAX_NAMES
MAX_CSL_TEXT_CHARS = MAX_TEXT_CHARS


def _omitted(value: Any) -> bool:
    return value is None


def _csl_field(alias: str | None = None) -> Any:
    return Field(default=None, alias=alias, exclude_if=_omitted)


class CslName(BaseModel):
    """A person (`family` + `given`) or an organisation (`literal`)."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    family: str | None = _csl_field()
    given: str | None = _csl_field()
    literal: str | None = _csl_field()
    suffix: str | None = _csl_field()
    dropping_particle: str | None = _csl_field("dropping-particle")
    non_dropping_particle: str | None = _csl_field("non-dropping-particle")

    @model_validator(mode="after")
    def _named(self) -> "CslName":
        if not (self.family or self.literal):
            raise ValueError("a name needs `family` or `literal`")
        return self


class CslDate(BaseModel):
    """`{"date-parts": [[2024, 5, 17]]}` (year, month, day; a second part is a
    range end), or a `literal`/`raw` date."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    date_parts: list[Annotated[list[int], Field(min_length=1, max_length=3)]] | None = Field(
        default=None, alias="date-parts", exclude_if=_omitted, min_length=1, max_length=2
    )
    literal: str | None = _csl_field()
    raw: str | None = _csl_field()
    season: int | str | None = _csl_field()
    circa: bool | int | str | None = _csl_field()


class CslItem(BaseModel):
    """A CSL-JSON item as stored: `type` and `title` always present, `id` the
    source's `kbSourceId`."""

    model_config = ConfigDict(extra="allow", populate_by_name=True)

    id: str | None = _csl_field()
    type: CslType
    title: str = Field(min_length=1)
    author: list[CslName] | None = _csl_field()
    editor: list[CslName] | None = _csl_field()
    issued: CslDate | None = _csl_field()
    accessed: CslDate | None = _csl_field()
    container_title: str | None = _csl_field("container-title")
    collection_title: str | None = _csl_field("collection-title")
    publisher: str | None = _csl_field()
    publisher_place: str | None = _csl_field("publisher-place")
    volume: str | None = _csl_field()
    issue: str | None = _csl_field()
    page: str | None = _csl_field()
    edition: str | None = _csl_field()
    number: str | None = _csl_field()
    genre: str | None = _csl_field()
    language: str | None = _csl_field()
    DOI: str | None = _csl_field()
    ISBN: str | None = _csl_field()
    ISSN: str | None = _csl_field()
    URL: str | None = _csl_field()

    def as_csl(self) -> dict[str, Any]:
        return self.model_dump(by_alias=True, exclude_none=True, mode="json")


class CslItemInput(CslItem):
    """A CSL-JSON item a user sends: at most `MAX_CSL_RECORD_BYTES` of JSON,
    `MAX_CSL_NAMES` names per role, `MAX_CSL_TEXT_CHARS` per text variable.
    Unknown CSL variables are dropped when stored."""

    @model_validator(mode="before")
    @classmethod
    def _bounded_size(cls, data: Any) -> Any:
        if isinstance(data, dict):
            try:
                size = item_bytes(data)
            except (TypeError, ValueError) as exc:
                raise ValueError("not a JSON object") from exc
            if size > MAX_CSL_RECORD_BYTES:
                raise ValueError(f"a record is at most {MAX_CSL_RECORD_BYTES} bytes of JSON")
        return data

    @model_validator(mode="after")
    def _bounded_fields(self) -> "CslItemInput":
        for role in (self.author, self.editor):
            if role is not None and len(role) > MAX_CSL_NAMES:
                raise ValueError(f"at most {MAX_CSL_NAMES} names per role")
        for name, value in self.as_csl().items():
            if isinstance(value, str) and len(value) > MAX_CSL_TEXT_CHARS:
                raise ValueError(f"`{name}` is longer than {MAX_CSL_TEXT_CHARS} characters")
        return self


class SourceCreate(BaseSchema):
    file_id: uuid.UUID
    type: SourceType | None = None
    authors: str | None = None
    year: SourceYear | None = None
    doi: str | None = None
    url: str | None = None
    description: str | None = None
    # Issue #375: the imported "no file yet" entry this file is.
    library_entry_id: uuid.UUID | None = None


class SourceUpdate(BaseSchema):
    type: SourceType | None = None
    authors: str | None = None
    year: SourceYear | None = None
    doi: str | None = None
    url: str | None = None
    description: str | None = None
    # A record makes the source's `bibStatus` `manual` (`bibSource` `user`),
    # which no job overwrites; `null` clears it back to `missing`. A record
    # saved exactly as `bibliography/lookup` returned it, with that result's
    # `lookupToken`, stays `verified` (`bibSource` the identifier kind).
    bib_record: CslItemInput | None = None
    bib_lookup_token: str | None = Field(default=None, pattern=r"^(doi|isbn|arxiv)\.[0-9a-f]{64}$")
    # Issue #187: the user made this source's pictures; its figures get no
    # credit line. `null` leaves it unchanged.
    own_work: bool | None = None


class BibliographyConfirm(BaseSchema):
    """The `bibResolvedAt` of the suggestion the user is confirming, as read."""

    bib_resolved_at: datetime


class BibliographyLookup(BaseSchema):
    """Exactly one identifier or a BibTeX entry."""

    doi: str | None = Field(default=None, min_length=1, max_length=300)
    isbn: str | None = Field(default=None, min_length=1, max_length=40)
    arxiv: str | None = Field(default=None, min_length=1, max_length=60)
    bibtex: str | None = Field(default=None, min_length=1, max_length=MAX_CSL_RECORD_BYTES)

    @model_validator(mode="after")
    def _exactly_one(self) -> "BibliographyLookup":
        given = [name for name in ("doi", "isbn", "arxiv", "bibtex") if getattr(self, name) is not None]
        if len(given) != 1:
            raise ValueError("give exactly one of doi, isbn, arxiv, bibtex")
        return self


class BibliographyLookupResult(BaseSchema):
    """A record for the source, not stored: `PATCH` it as `bibRecord` (with
    `lookupToken` as `bibLookupToken`) to keep it."""

    record: CslItem
    status: BibStatus
    source: str | None = None
    # Set for a verified identifier lookup: saved unchanged, the record stays `verified`.
    lookup_token: str | None = None


class SourceJobCreate(BaseSchema):
    kind: str = Field(min_length=1, max_length=64)


# `lookups_unanswered`: the services did not answer on the record lookup's last attempt; the rest
# (issue #401) say why a scan gave no text to look up: `scan` - no text layer and OCR is off,
# `ocr_failed` - OCR failed on a page, `ocr_language` - read without a model for the book's language.
# `no_llm_key` (issue #481, `bibliography` and `figures`): the person the job is for has no usable
# LLM key under `LLM_KEY_POLICY`, so no model read the file or described its figures.
SourceJobReason = Literal["lookups_unanswered", "scan", "ocr_failed", "ocr_language", "no_llm_key"]
_REASONS = frozenset(get_args(SourceJobReason))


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
    # Why a job that succeeded left nothing (e.g. the record lookup could not reach the services
    # on its last attempt: the source stays `missing`): `reason` as a code, `note` as words.
    reason: SourceJobReason | None = None
    note: str | None = None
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
    # Issue #175: the bibliographic record (CSL-JSON, `id` = `kbSourceId`).
    bib_status: BibStatus
    bib_source: str | None = None
    bib_record: CslItem | None = None
    bib_resolved_at: datetime | None = None
    jobs: list[SourceJob]
    own_work: bool = False
    # Pages (PDF) or slides (PPTX) the file has, once the bibliography job read it.
    locator_count: int | None = None
    # Kept (not excluded) figures mined from the source.
    figures_count: int = 0


def _job_note(job: SourceJobDomain) -> str | None:
    note = (job.result or {}).get("note")
    return note if isinstance(note, str) else None


def _job_reason(job: SourceJobDomain) -> SourceJobReason | None:
    reason = (job.result or {}).get("reason")
    return reason if reason in _REASONS else None


def source_job_to_schema(job: SourceJobDomain) -> SourceJob:
    return SourceJob(
        id=job.id,
        kind=job.kind,
        status=job.status,
        attempts=job.attempts,
        max_attempts=job.max_attempts,
        error=job.error,
        reason=_job_reason(job),
        note=_job_note(job),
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
        bib_status=source.bib_status,
        bib_source=source.bib_source,
        bib_record=CslItem.model_validate(source.bib_record) if source.bib_record is not None else None,
        bib_resolved_at=source.bib_resolved_at,
        jobs=[source_job_to_schema(job) for job in source.jobs],
        own_work=source.own_work,
        locator_count=source.locator_count,
        figures_count=source.figures_count,
    )
