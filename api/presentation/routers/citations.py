"""Citation styles and a project's rendered citations (issue #176)."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Header, Query, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from api.application.citations import CitationPreview, CitationPreviewService
from api.application.sources import SourceService
from api.core.db import get_session
from api.infrastructure.db.outline_repository import SqlAlchemyOutlineRepository
from api.infrastructure.db.repositories import SqlAlchemyProjectRepository
from api.infrastructure.db.run_repository import SqlAlchemyRunRepository
from api.presentation.routers.sources import get_source_service
from api.presentation.schemas.citations import (
    BibliographyEntry,
    CitationStyle,
    ProjectCitations,
    RenderedCitation,
    UnresolvedCitation,
)
from engine.assemble.styles import available_styles

from api.application.access import Capability, ProjectAccess
from api.presentation.access import project_rule, signed_in
from api.domain.models import User

router = APIRouter(tags=["citations"])

# The browser may keep a rendering but must ask (`If-None-Match`) before using it.
_REVALIDATE = "private, no-cache"


def get_citation_preview_service(session: AsyncSession = Depends(get_session)) -> CitationPreviewService:
    return CitationPreviewService(
        SqlAlchemyProjectRepository(session),
        SqlAlchemyOutlineRepository(session),
        SqlAlchemyRunRepository(session),
    )


@router.get("/citation-styles", response_model=list[CitationStyle])
async def list_citation_styles(
    _user: User = Depends(signed_in),
) -> list[CitationStyle]:
    """The CSL styles shipped with the engine (`engine/styles/`)."""
    # Notes styles are left out: a book in the app cites in the text (the preview shows one rendering
    # per citation, where a notes style prints later notes short or as "Ibid.").
    return [
        CitationStyle(id=style.id, title=style.title, format=style.format)
        for style in available_styles()
        if style.format != "note"
    ]


def _to_schema(preview: CitationPreview) -> ProjectCitations:
    return ProjectCitations(
        style=CitationStyle(id=preview.style.id, title=preview.style.title, format=preview.style.format),
        language=preview.language,
        clusters={sig: RenderedCitation(markdown=r.markdown, text=r.text) for sig, r in preview.clusters.items()},
        bibliography=[
            BibliographyEntry(
                kb_source_id=entry.id,
                source_id=source.source_id if (source := preview.sources.get(entry.id)) else None,
                label=entry.label,
                markdown=entry.markdown,
                text=entry.text,
                status=source.status if source else None,
            )
            for entry in preview.bibliography
        ],
        unresolved=[
            UnresolvedCitation(key=key, node_ids=[uuid.UUID(node) for node in nodes])
            for key, nodes in preview.unresolved.items()
        ],
    )


@router.get(
    "/projects/{project_id}/citations",
    response_model=ProjectCitations,
    responses={
        304: {"description": "The rendering the `If-None-Match` ETag names is still current."},
        503: {"description": "pandoc is missing (`code: pandoc_missing`) or failed (`citeproc_failed`)."},
    },
)
async def get_project_citations(
    project_id: uuid.UUID,
    response: Response,
    style: str | None = Query(default=None, description="A style id or alias; default: the project's."),
    if_none_match: str | None = Header(default=None),
    service: CitationPreviewService = Depends(get_citation_preview_service),
    source_service: SourceService = Depends(get_source_service),
    access: ProjectAccess = Depends(project_rule(Capability.read)),
) -> ProjectCitations | Response:
    """Every citation cluster of the project's outline rendered in `style`,
    numbered in outline order, plus the bibliography: keyed by cluster
    signature (the marker keys of one citation, `|`-joined as written)."""
    sources = await source_service.list_all(project_id)
    result = await service.render(project_id, sources, style=style, if_none_match=if_none_match)
    if isinstance(result, str):
        return Response(
            status_code=status.HTTP_304_NOT_MODIFIED,
            headers={"ETag": f'"{result}"', "Cache-Control": _REVALIDATE},
        )
    response.headers["ETag"] = f'"{result.etag}"'
    response.headers["Cache-Control"] = _REVALIDATE
    return _to_schema(result)
