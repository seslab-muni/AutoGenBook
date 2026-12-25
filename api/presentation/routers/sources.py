from __future__ import annotations

import uuid
from functools import lru_cache

from fastapi import APIRouter, Depends, Response
from sqlalchemy.ext.asyncio import AsyncSession
from starlette import status

from api.application.bibliography import LookupLimiter, LookupResolver, lookup_token
from api.application.source_job_kinds import default_registry
from api.application.source_jobs import SourceJobRegistry
from api.application.library import LibraryService
from api.application.sources import SourceService
from api.core.db import get_session
from api.core.settings import Settings, get_settings
from api.domain.models import User
from api.infrastructure.db.figure_repository import SqlAlchemySourceFigureRepository
from api.infrastructure.db.library_repository import SqlAlchemyLibraryRepository
from api.infrastructure.db.file_repository import SqlAlchemyFileRepository
from api.infrastructure.db.repositories import SqlAlchemyProjectRepository
from api.infrastructure.db.outline_repository import SqlAlchemyOutlineRepository
from api.infrastructure.db.source_repository import SqlAlchemySourceRepository
from api.infrastructure.queue.source_jobs import SqlAlchemySourceJobQueue
from api.application.access import AccessService, Capability, ProjectAccess
from api.presentation.access import get_access_service, project_rule

from api.presentation.schemas.common import Page, PageParams
from api.presentation.schemas.sources import (
    BibliographyConfirm,
    BibliographyLookup,
    BibliographyLookupResult,
    CslItem,
    Source,
    SourceCreate,
    SourceJob,
    SourceJobCreate,
    SourceUpdate,
    source_job_to_schema,
    source_to_schema,
)

from engine.bibliography import Resolver

router = APIRouter(prefix="/projects/{project_id}/sources", tags=["sources"])


def get_source_job_registry() -> SourceJobRegistry:
    return default_registry()


@lru_cache
def get_lookup_resolver() -> LookupResolver:
    """One resolver per API process (closed in `api.main.lifespan`)."""
    return LookupResolver()


@lru_cache
def get_lookup_limiter() -> LookupLimiter:
    return LookupLimiter(get_settings().bib_lookup_per_minute)


def get_bib_resolver(holder: LookupResolver = Depends(get_lookup_resolver)) -> Resolver:
    """The engine resolver for identifier lookups, configured by this
    process's `AUTOGENBOOK_BIB_*` (no LLM)."""
    return holder.get()


def get_source_service(
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
    registry: SourceJobRegistry = Depends(get_source_job_registry),
) -> SourceService:
    return SourceService(
        project_repository=SqlAlchemyProjectRepository(session),
        file_repository=SqlAlchemyFileRepository(session),
        source_repository=SqlAlchemySourceRepository(session),
        source_job_repository=SqlAlchemySourceJobQueue(session),
        job_registry=registry,
        max_job_attempts=settings.source_job_max_attempts,
        outline_repository=SqlAlchemyOutlineRepository(session),
        figure_repository=SqlAlchemySourceFigureRepository(session),
    )


def get_library_service(
    session: AsyncSession = Depends(get_session),
    sources: SourceService = Depends(get_source_service),
) -> LibraryService:
    """Imported reference libraries (issue #375; `api.presentation.routers.library`)."""
    return LibraryService(SqlAlchemyLibraryRepository(session), sources)


@router.get("", response_model=Page[Source])
async def list_sources(
    project_id: uuid.UUID,
    params: PageParams = Depends(),
    service: SourceService = Depends(get_source_service),
    access: ProjectAccess = Depends(project_rule(Capability.read)),
) -> Page[Source]:
    rows, total = await service.list(project_id, limit=params.limit, offset=params.offset)
    return Page[Source](
        items=[source_to_schema(source, file) for source, file in rows],
        total=total,
        limit=params.limit,
        offset=params.offset,
    )


@router.post("", response_model=Source, status_code=status.HTTP_201_CREATED)
async def add_source(
    project_id: uuid.UUID,
    body: SourceCreate,
    service: SourceService = Depends(get_source_service),
    library: LibraryService = Depends(get_library_service),
    access: ProjectAccess = Depends(project_rule(Capability.sources)),
    access_service: AccessService = Depends(get_access_service),
) -> Source:
    """Attach one of the caller's own uploads (issue #341). With `libraryEntryId` (issue #375)
    the file is that "no file yet" entry's: the source gets its record (`manual`, `bibSource`
    `import`) and the entry leaves the list. `404 library_entry_not_found`."""
    await access_service.require_own_upload(
        access.user, body.file_id, not_found=f"file {body.file_id} does not exist"
    )
    fields = dict(
        source_type=body.type,
        authors=body.authors,
        year=body.year,
        doi=body.doi,
        url=body.url,
        description=body.description,
    )
    if body.library_entry_id is not None:
        source, file = await library.attach(
            project_id, body.library_entry_id, file_id=body.file_id, requested_by=access.user.id, **fields
        )
    else:
        source, file = await service.add(project_id, file_id=body.file_id, requested_by=access.user.id, **fields)
    return source_to_schema(source, file)


@router.get("/{source_id}", response_model=Source)
async def get_source(
    project_id: uuid.UUID,
    source_id: uuid.UUID,
    service: SourceService = Depends(get_source_service),
    access: ProjectAccess = Depends(project_rule(Capability.read)),
) -> Source:
    source, file = await service.get(project_id, source_id)
    return source_to_schema(source, file)


@router.patch("/{source_id}", response_model=Source)
async def update_source(
    project_id: uuid.UUID,
    source_id: uuid.UUID,
    body: SourceUpdate,
    service: SourceService = Depends(get_source_service),
    settings: Settings = Depends(get_settings),
    access: ProjectAccess = Depends(project_rule(Capability.sources)),
) -> Source:
    changes = body.model_dump(exclude_unset=True, exclude={"bib_record", "bib_lookup_token"})
    if "bib_record" in body.model_fields_set:
        changes["bib_record"] = body.bib_record.as_csl() if body.bib_record is not None else None
    if "type" in changes:
        # `Source.type` on the wire is `Source.source_type` in the domain
        # model (`SourceService.add` does the same translation for `POST`) -
        # `SourceService.update`'s `setattr(source, field_name, value)`
        # needs the domain attribute name, not the schema's.
        changes["source_type"] = changes.pop("type")
    if changes.get("own_work", False) is None:
        del changes["own_work"]
    source, file = await service.update(
        project_id, source_id, changes,
        lookup_token=body.bib_lookup_token, lookup_secret=settings.auth_jwt_secret,
    )
    return source_to_schema(source, file)


@router.delete("/{source_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_source(
    project_id: uuid.UUID,
    source_id: uuid.UUID,
    service: SourceService = Depends(get_source_service),
    access: ProjectAccess = Depends(project_rule(Capability.sources)),
) -> None:
    await service.remove(project_id, source_id)


@router.post(
    "/{source_id}/jobs",
    response_model=SourceJob,
    status_code=status.HTTP_202_ACCEPTED,
    responses={
        status.HTTP_200_OK: {
            "model": SourceJob,
            "description": "A job of this kind was already queued or running; it is returned.",
        }
    },
)
async def enqueue_source_job(
    project_id: uuid.UUID,
    source_id: uuid.UUID,
    body: SourceJobCreate,
    response: Response,
    service: SourceService = Depends(get_source_service),
    access: ProjectAccess = Depends(project_rule(Capability.sources)),
) -> SourceJob:
    """Queue the source's `kind` job again (e.g. after it failed): 202. If one
    is already queued or running, that job is returned instead: 200."""
    job, created = await service.enqueue_job(project_id, source_id, body.kind, requested_by=access.user.id)
    if not created:
        response.status_code = status.HTTP_200_OK
    return source_job_to_schema(job)


@router.post("/{source_id}/bibliography/confirm", response_model=Source)
async def confirm_source_bibliography(
    project_id: uuid.UUID,
    source_id: uuid.UUID,
    body: BibliographyConfirm,
    service: SourceService = Depends(get_source_service),
    access: ProjectAccess = Depends(project_rule(Capability.sources)),
) -> Source:
    """Accept the `suggested` record the user saw (`bibResolvedAt` as read)
    as is: `bibStatus` becomes `manual`. 409 `bib_not_suggested` for any
    other status, `bib_changed` when it was re-resolved since."""
    source, file = await service.confirm_bibliography(project_id, source_id, body.bib_resolved_at)
    return source_to_schema(source, file)


@router.post("/{source_id}/bibliography/lookup", response_model=BibliographyLookupResult)
async def lookup_source_bibliography(
    project_id: uuid.UUID,
    source_id: uuid.UUID,
    body: BibliographyLookup,
    service: SourceService = Depends(get_source_service),
    resolver: Resolver = Depends(get_bib_resolver),
    limiter: LookupLimiter = Depends(get_lookup_limiter),
    settings: Settings = Depends(get_settings),
    access: ProjectAccess = Depends(project_rule(Capability.sources)),
) -> BibliographyLookupResult:
    """The record for one DOI, ISBN, arXiv id or BibTeX entry, with the
    source's `kbSourceId` as its `id`. Nothing is stored: `PATCH` the record
    as `bibRecord` to keep it. 422 for a malformed identifier or entry, 404
    when the service knows none, 503 when lookups are off or the service
    did not answer (a BibTeX entry needs no lookup)."""
    if body.bibtex is None:
        limiter.acquire(access.user.id)
    result = await service.lookup_bibliography(
        project_id, source_id, resolver, doi=body.doi, isbn=body.isbn, arxiv=body.arxiv, bibtex=body.bibtex
    )
    token = (
        lookup_token(settings.auth_jwt_secret, result.record["id"], result.record, result.source)
        if result.status == "verified"
        else None
    )
    return BibliographyLookupResult(
        record=CslItem.model_validate(result.record), status=result.status, source=result.source,
        lookup_token=token,
    )
