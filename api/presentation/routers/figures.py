"""Figures mined from project sources (issue #187)."""

from __future__ import annotations

import uuid
from typing import Literal

from fastapi import APIRouter, Depends, Path, Query
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from api.application.figures import FigureService
from api.core.db import get_session
from api.domain.ports import FileStorage
from api.infrastructure.db.figure_repository import SqlAlchemySourceFigureRepository
from api.infrastructure.db.repositories import SqlAlchemyProjectRepository
from api.infrastructure.db.source_repository import SqlAlchemySourceRepository
from api.application.access import Capability, ProjectAccess
from api.presentation.access import project_rule
from api.presentation.deps import get_file_storage
from api.presentation.schemas.common import Page, PageParams
from api.presentation.schemas.figures import SourceFigure, SourceFigureUpdate, figure_to_schema

router = APIRouter(prefix="/projects/{project_id}", tags=["figures"])

# Engine figure ids: `fig_<kb source id>_<locator>_<n>` (letters, digits, `_`, `-`).
FigureKey = Path(pattern=r"^fig_[A-Za-z0-9_\-]{1,256}$")
# Figures may be cached by the browser, never by shared caches.
IMAGE_CACHE_CONTROL = "private, max-age=3600"


def get_figure_service(
    session: AsyncSession = Depends(get_session),
    storage: FileStorage = Depends(get_file_storage),
) -> FigureService:
    return FigureService(
        project_repository=SqlAlchemyProjectRepository(session),
        source_repository=SqlAlchemySourceRepository(session),
        figure_repository=SqlAlchemySourceFigureRepository(session),
        storage=storage,
    )


@router.get("/sources/{source_id}/figures", response_model=list[SourceFigure])
async def list_source_figures(
    project_id: uuid.UUID,
    source_id: uuid.UUID,
    service: FigureService = Depends(get_figure_service),
    access: ProjectAccess = Depends(project_rule(Capability.read)),
) -> list[SourceFigure]:
    """Every figure of the source, excluded ones included, in reading order."""
    figures = await service.list_for_source(project_id, source_id)
    return [figure_to_schema(figure, author=access.has(Capability.edit)) for figure in figures]


@router.patch("/sources/{source_id}/figures/{figure_id}", response_model=SourceFigure)
async def update_source_figure(
    project_id: uuid.UUID,
    source_id: uuid.UUID,
    figure_id: uuid.UUID,
    body: SourceFigureUpdate,
    service: FigureService = Depends(get_figure_service),
    access: ProjectAccess = Depends(project_rule(Capability.sources)),
) -> SourceFigure:
    figure = await service.update(
        project_id, source_id, figure_id, body.model_dump(exclude_unset=True)
    )
    return figure_to_schema(figure, author=access.has(Capability.edit))


@router.get("/figures", response_model=Page[SourceFigure])
async def search_figures(
    project_id: uuid.UUID,
    q: str | None = Query(default=None, max_length=200),
    params: PageParams = Depends(),
    service: FigureService = Depends(get_figure_service),
    access: ProjectAccess = Depends(project_rule(Capability.read)),
) -> Page[SourceFigure]:
    """The project's kept figures, optionally only those whose caption, label
    or description contains every word of `q` (case-insensitive)."""
    figures, total = await service.search(
        project_id, q, limit=params.limit, offset=params.offset
    )
    return Page[SourceFigure](
        items=[figure_to_schema(figure, author=access.has(Capability.edit)) for figure in figures],
        total=total,
        limit=params.limit,
        offset=params.offset,
    )


@router.get(
    "/figures/{figure_key}/image",
    response_class=StreamingResponse,
    responses={200: {"content": {"image/png": {}, "image/jpeg": {}}}},
)
async def get_figure_image(
    project_id: uuid.UUID,
    figure_key: str = FigureKey,
    size: Literal["thumb", "full"] = Query(default="full"),
    service: FigureService = Depends(get_figure_service),
    access: ProjectAccess = Depends(project_rule(Capability.read)),
) -> StreamingResponse:
    """The figure's image (`full`) or a JPEG at most 320 px on its long edge
    (`thumb`). Excluded figures are served too (users bring them back)."""
    figure, content_type, chunks = await service.open_image(project_id, figure_key, size)
    headers = {
        "Cache-Control": IMAGE_CACHE_CONTROL,
        "ETag": f'"{figure.sha256}-{size}"',
        "X-Content-Type-Options": "nosniff",
    }
    return StreamingResponse(chunks, media_type=content_type, headers=headers)
