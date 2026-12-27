"""How a book's text came to be (issue #384): the record per book and per section, and the
statement an export closes with."""

from __future__ import annotations

import uuid
from dataclasses import asdict

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from api.application.access import Capability, ProjectAccess
from api.application.provenance import ProvenanceService, SectionRecord
from api.application.sources import SourceService
from api.core.db import get_session
from api.infrastructure.db.figure_repository import SqlAlchemySourceFigureRepository
from api.infrastructure.db.digest_repository import SqlAlchemyDigestRepository
from api.infrastructure.db.outline_repository import SqlAlchemyOutlineRepository
from api.infrastructure.db.provenance_repository import SqlAlchemyProvenanceRepository
from api.infrastructure.db.repositories import SqlAlchemyProjectRepository
from api.presentation.access import project_rule
from api.presentation.routers.sources import get_source_service
from api.presentation.schemas.provenance import AiUseFacts, BookProvenance, DigestProvenance, SectionProvenance

router = APIRouter(prefix="/projects/{project_id}", tags=["provenance"])


def get_provenance_service(
    session: AsyncSession = Depends(get_session),
    sources: SourceService = Depends(get_source_service),
) -> ProvenanceService:
    return ProvenanceService(
        SqlAlchemyProvenanceRepository(session),
        SqlAlchemyProjectRepository(session),
        SqlAlchemyOutlineRepository(session),
        sources,
        SqlAlchemyDigestRepository(session),
        SqlAlchemySourceFigureRepository(session),
    )


def _section(record: SectionRecord) -> SectionProvenance:
    return SectionProvenance.model_validate(asdict(record))


@router.get("/provenance", response_model=BookProvenance)
async def book_provenance(
    project_id: uuid.UUID,
    service: ProvenanceService = Depends(get_provenance_service),
    access: ProjectAccess = Depends(project_rule(Capability.read)),
) -> BookProvenance:
    """Every section with text, in outline order: drafted by the system (which runs, models,
    review rounds, the sources the newest draft cites), changed by people since, accepted
    suggestions, comments; the book's facts summed and the statement an export writes from
    them in the book's language (Czech, else English)."""
    book = await service.book(project_id)
    return BookProvenance(
        sections=[_section(s) for s in book.record.sections],
        digests=[DigestProvenance.model_validate(asdict(d)) for d in book.record.digests],
        facts=AiUseFacts.model_validate(asdict(book.record.facts)),
        language=book.language,
        statement=book.statement,
        enabled=book.enabled,
    )


@router.get(
    "/outline/{node_id}/provenance",
    response_model=SectionProvenance,
    responses={204: {"description": "The section has no text."}},
)
async def section_provenance(
    project_id: uuid.UUID,
    node_id: uuid.UUID,
    service: ProvenanceService = Depends(get_provenance_service),
    access: ProjectAccess = Depends(project_rule(Capability.read)),
) -> SectionProvenance | Response:
    """One section's record (`204` when it has no text)."""
    record = await service.section(project_id, node_id)
    if record is None:
        return Response(status_code=status.HTTP_204_NO_CONTENT)
    return _section(record)
