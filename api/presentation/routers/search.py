"""Search in the book (issue #292)."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from api.application.book_search import (
    BookSearchService,
    IndexCache,
    embed_model,
    get_index_cache,
    runner_query_embedder,
)
from api.application.revisions import RevisionRunner
from api.core.db import get_session
from api.core.settings import Settings, get_settings
from api.domain.models import User
from api.application.access import Capability, ProjectAccess
from api.presentation.access import project_rule
from api.presentation.deps import get_revision_runner
from api.presentation.schemas.search import (
    BookSearchIndex,
    BookSearchRequest,
    BookSearchResponse,
    BookSearchResult,
)

router = APIRouter(tags=["search"])


def get_book_search_service(
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
    runner: RevisionRunner = Depends(get_revision_runner),
    cache: IndexCache = Depends(get_index_cache),
) -> BookSearchService:
    return BookSearchService(
        session,
        settings,
        query_embedder=runner_query_embedder(runner),
        model=embed_model(runner.environment),
        cache=cache,
    )


@router.post("/projects/{project_id}/search", response_model=BookSearchResponse)
async def search_book(
    project_id: uuid.UUID,
    body: BookSearchRequest,
    service: BookSearchService = Depends(get_book_search_service),
    access: ProjectAccess = Depends(project_rule(Capability.read)),
) -> BookSearchResponse:
    """Passages of the book that say what `query` asks for: by its words
    (every inflected form) and by meaning (embeddings), ranked. Answers from
    what is indexed while the index is building, and from the word index alone
    when the query cannot be embedded (`index.state`). A query under three
    characters gets no results."""
    outcome = await service.search(project_id, access.user, body.query, limit=body.limit)
    return BookSearchResponse(
        results=[
            BookSearchResult(
                node_id=hit.node_id,
                section_number=hit.section_number,
                title=hit.title,
                start=hit.start,
                end=hit.end,
                snippet=hit.snippet,
                score=hit.score,
                match=hit.match,
            )
            for hit in outcome.results
        ],
        index=BookSearchIndex(state=outcome.state, sections=outcome.sections, indexed=outcome.indexed),
    )
