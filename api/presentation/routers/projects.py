from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Query, Response, status
from fastapi.responses import JSONResponse, PlainTextResponse
from sqlalchemy.ext.asyncio import AsyncSession

from api.application.book_spec import SpecRenderer, StructureBuilder
from api.application.outline import OutlineService
from api.application.projects import ProjectService
from api.application.sources import SourceService
from api.core.db import get_session
from api.core.settings import Settings, get_settings
from api.domain.models import Project as ProjectDomain
from api.domain.models import ProjectRole, User
from api.infrastructure.db.outline_repository import SqlAlchemyOutlineRepository
from api.infrastructure.db.repositories import SqlAlchemyProjectRepository
from api.infrastructure.db.run_repository import SqlAlchemyRunRepository
from api.application.access import (
    ROLE_CAPABILITIES,
    AccessService,
    Capability,
    ProjectAccess,
    capabilities_of,
)
from api.presentation.access import get_access_service, project_rule, signed_in
from api.presentation.deps import get_outline_service
from api.presentation.routers.sources import get_source_service
from api.presentation.schemas.common import Page, PageParams
from api.presentation.schemas.projects import (
    Project,
    ProjectCreate,
    ProjectPermissions,
    ProjectSummary,
    ProjectUpdate,
)
from api.presentation.schemas.spec import BookStructure

router = APIRouter(prefix="/projects", tags=["projects"])


def get_project_service(
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> ProjectService:
    return ProjectService(
        SqlAlchemyProjectRepository(session),
        SqlAlchemyRunRepository(session),
        SqlAlchemyOutlineRepository(session),
        settings,
    )


async def _to_schema(
    project: ProjectDomain,
    source_service: SourceService,
    role: ProjectRole | None,
    capabilities: frozenset[Capability],
) -> Project:
    sources_count = await source_service.count(project.id)
    return Project(
        my_role=role,
        can=ProjectPermissions.of(capabilities),
        id=project.id,
        owner_id=project.owner_id,
        owner_name=project.owner_name,
        title=project.title,
        subtitle=project.subtitle,
        authors=project.authors,
        topic=project.topic,
        target_audience=project.target_audience,
        total_pages_budget=project.total_pages_budget,
        equation_frequency_level=project.equation_frequency_level,
        do_consider_outline=project.do_consider_outline,
        do_consider_previous_sections=project.do_consider_previous_sections,
        output_format=project.output_format,
        max_outline_levels=project.max_outline_levels,
        additional_requirements=project.additional_requirements,
        llm_model=project.llm_model,
        language=project.language,  # type: ignore[arg-type]
        citation_style=project.citation_style,
        extended_reviews=project.extended_reviews,
        ai_statement=project.ai_statement,
        chapter_digests=project.chapter_digests,
        sources_count=sources_count,
        last_run_id=project.last_run_id,
        created_at=project.created_at,
        updated_at=project.updated_at,
    )


async def _add_sources(
    project_id: uuid.UUID, sources: list, source_service: SourceService, user: User
) -> None:
    for source_input in sources:
        await source_service.add(
            project_id,
            file_id=source_input.file_id,
            source_type=source_input.type,
            authors=source_input.authors,
            year=source_input.year,
            doi=source_input.doi,
            url=source_input.url,
            description=source_input.description,
            requested_by=user.id,
        )


@router.get("", response_model=Page[ProjectSummary])
async def list_projects(
    params: PageParams = Depends(),
    service: ProjectService = Depends(get_project_service),
    settings: Settings = Depends(get_settings),
    user: User = Depends(signed_in),
) -> Page[ProjectSummary]:
    """The projects the signed-in user owns or is a member of, each with their
    role and what it allows (issue #341)."""
    observe = settings.project_access == "observe"
    summaries, total = await service.list(
        viewer=user.id, limit=params.limit, offset=params.offset, everything=observe
    )
    return Page[ProjectSummary](
        items=[
            ProjectSummary.model_validate(
                {
                    **{name: getattr(summary, name) for name in ProjectSummary.model_fields if name != "can"},
                    "can": ProjectPermissions.of(capabilities_of(summary.my_role, observe=observe)),
                }
            )
            for summary in summaries
        ],
        total=total,
        limit=params.limit,
        offset=params.offset,
    )


@router.post("", response_model=Project, status_code=status.HTTP_201_CREATED)
async def create_project(
    body: ProjectCreate,
    user: User = Depends(signed_in),
    service: ProjectService = Depends(get_project_service),
    source_service: SourceService = Depends(get_source_service),
    outline_service: OutlineService = Depends(get_outline_service),
    access_service: AccessService = Depends(get_access_service),
) -> Project:
    # Issue #341: a new project's sources may only be the caller's own uploads.
    for source_input in body.sources or []:
        await access_service.require_own_upload(
            user, source_input.file_id, not_found=f"file {source_input.file_id} does not exist"
        )
    payload = body.model_dump(exclude={"sources", "outline"})
    project = await service.create(owner_id=user.id, owner_name=user.display_name, **payload)
    try:
        # Best-effort atomicity: if a source fails validation (unknown file,
        # not KB-eligible, duplicate) or the wizard outline fails validation
        # (e.g. deeper than `maxOutlineLevels`, raised by
        # `OutlineService.replace` as `ValidationFailed` -> 422), roll back
        # the just-created project (and any sources already inserted) so the
        # client never sees a half-populated / orphaned one on a 422 (issue #49).
        if body.sources:
            await _add_sources(project.id, body.sources, source_service, user)
        wizard_outline = body.outline
        if wizard_outline is not None:
            tree = [entry.model_dump(exclude_unset=True) for entry in wizard_outline]
            await outline_service.replace(project.id, tree)
    except Exception:
        await service.delete(project.id)
        raise
    return await _to_schema(project, source_service, ProjectRole.owner, ROLE_CAPABILITIES[ProjectRole.owner])


@router.get("/{project_id}", response_model=Project)
async def get_project(
    project_id: uuid.UUID,
    service: ProjectService = Depends(get_project_service),
    source_service: SourceService = Depends(get_source_service),
    access: ProjectAccess = Depends(project_rule(Capability.read)),
) -> Project:
    project = await service.get(project_id)
    return await _to_schema(project, source_service, access.role, access.capabilities)


@router.patch("/{project_id}", response_model=Project)
async def update_project(
    project_id: uuid.UUID,
    body: ProjectUpdate,
    service: ProjectService = Depends(get_project_service),
    source_service: SourceService = Depends(get_source_service),
    access: ProjectAccess = Depends(project_rule(Capability.settings)),
) -> Project:
    changes = body.model_dump(exclude_unset=True)
    project = await service.update(project_id, changes)
    return await _to_schema(project, source_service, access.role, access.capabilities)


@router.delete("/{project_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_project(
    project_id: uuid.UUID,
    service: ProjectService = Depends(get_project_service),
    access: ProjectAccess = Depends(project_rule(Capability.delete)),
) -> Response:
    await service.delete(project_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/{project_id}/duplicate", response_model=Project, status_code=status.HTTP_201_CREATED
)
async def duplicate_project(
    project_id: uuid.UUID,
    service: ProjectService = Depends(get_project_service),
    source_service: SourceService = Depends(get_source_service),
    outline_service: OutlineService = Depends(get_outline_service),
    access: ProjectAccess = Depends(project_rule(Capability.duplicate)),
) -> Project:
    original_sources = await source_service.list_all(project_id)
    project = await service.duplicate(project_id, owner_id=access.user.id)
    source_id_map: dict[uuid.UUID, uuid.UUID] = {}
    for source, _file in original_sources:
        copy, _copy_file = await source_service.add(
            project.id,
            file_id=source.file_id,
            source_type=source.source_type,
            authors=source.authors,
            year=source.year,
            doi=source.doi,
            url=source.url,
            description=source.description,
            own_work=source.own_work,
            requested_by=access.user.id,
        )
        source_id_map[source.id] = copy.id
    await outline_service.duplicate_from(project_id, project.id, source_id_map=source_id_map)
    # The copy is the caller's; members are not copied.
    return await _to_schema(project, source_service, ProjectRole.owner, ROLE_CAPABILITIES[ProjectRole.owner])


@router.get(
    "/{project_id}/spec",
    response_model=None,
    responses={
        200: {
            "description": "The project's spec, as plain text (`?format=txt`) or "
            "the CLI's `book_structure.json`-shaped JSON (`?format=json`).",
            "model": BookStructure,
            "content": {"text/plain": {"schema": {"type": "string"}}},
        }
    },
)
async def get_project_spec(
    project_id: uuid.UUID,
    format: str = Query(default="txt", pattern="^(txt|json)$"),
    include_outline: bool = Query(default=True, alias="includeOutline"),
    service: ProjectService = Depends(get_project_service),
    outline_service: OutlineService = Depends(get_outline_service),
    access: ProjectAccess = Depends(project_rule(Capability.read)),
) -> Response:
    project = await service.get(project_id)
    tree, _total = await outline_service.list(project_id, format="tree")
    if format == "json":
        # `--use-json`: the project's own outline is rendered as the CLI's
        # structure directly, its nodes locked against LLM re-subdivision.
        structure = StructureBuilder.build(project, tree, lock_nodes=True)
        return JSONResponse(structure)
    # `--use-txt`: natural-language spec; when it carries outline headings
    # the CLI parses them verbatim instead of asking the LLM to structure it.
    text = SpecRenderer.render(project, tree, include_outline=include_outline)
    return PlainTextResponse(text)
