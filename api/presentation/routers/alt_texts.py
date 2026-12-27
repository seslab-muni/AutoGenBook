"""Text alternatives of the figures a book places (issue #459): the list (the export dialog's
count, the Figures dialog) and a person's word on one figure's text."""

from __future__ import annotations

import uuid

from dataclasses import replace

from fastapi import APIRouter, Depends, Path
from sqlalchemy.ext.asyncio import AsyncSession

from api.application.access import Capability, ProjectAccess
from api.application.alt_texts import AltTextService, PlacedFigure as PlacedFigureModel
from api.core.db import get_session
from api.core.errors import NotFound
from api.infrastructure.db.figure_repository import SqlAlchemySourceFigureRepository
from api.infrastructure.db.outline_repository import SqlAlchemyOutlineRepository
from api.infrastructure.db.repositories import SqlAlchemyProjectRepository
from api.presentation.access import project_rule
from api.presentation.schemas.alt_texts import AltTextUpdate, PlacedFigure, PlacedFigures

router = APIRouter(prefix="/projects/{project_id}", tags=["figures"])
FigureKey = Path(pattern=r"^fig_[A-Za-z0-9_\-]{1,256}$")  # as `routers/figures.py`


def get_alt_text_service(session: AsyncSession = Depends(get_session)) -> AltTextService:
    return AltTextService(
        SqlAlchemySourceFigureRepository(session), SqlAlchemyOutlineRepository(session), SqlAlchemyProjectRepository(session)
    )


def _out(placed: PlacedFigureModel, *, author: bool) -> PlacedFigure:
    """`author`: the role may edit and sees drafts to check them; anyone else gets a text alternative
    only once confirmed - what an export prints."""
    figure, node = placed.figure, placed.node
    return PlacedFigure(
        key=figure.figure_key, figure_id=figure.id, source_id=figure.source_id, node_id=node.id,
        section_number=node.section_number, section_title=node.title, caption=placed.caption or figure.effective_caption or "",
        sentence=placed.sentence, is_table=bool(figure.table_rows),
        alt_text=figure.alt_text if author or figure.alt_state == "confirmed" else None,
        alt_state=figure.alt_state, alt_drafted=figure.alt_drafted, alt_at=figure.alt_at,
    )


@router.get("/figures/placed", response_model=PlacedFigures)
async def placed_figures(
    project_id: uuid.UUID,
    service: AltTextService = Depends(get_alt_text_service),
    access: ProjectAccess = Depends(project_rule(Capability.read)),
) -> PlacedFigures:
    """Every figure the book places, in book order, with the sentence that refers to it and its text
    alternative; `unconfirmed` counts the pictures whose text alternative nobody confirmed."""
    items = [_out(p, author=access.has(Capability.edit)) for p in await service.placed(project_id)]
    return PlacedFigures(items=items, unconfirmed=sum(1 for i in items if not i.is_table and i.alt_state != "confirmed"))


@router.put("/figures/{figure_key}/alt", response_model=PlacedFigure)
async def save_alt_text(
    project_id: uuid.UUID,
    body: AltTextUpdate,
    figure_key: str = FigureKey,
    service: AltTextService = Depends(get_alt_text_service),
    access: ProjectAccess = Depends(project_rule(Capability.edit)),
) -> PlacedFigure:
    """A person's word on a figure's text alternative (needs `edit`, as the text does): confirm the
    draft, correct it, write one, or clear it. The figure as the list shows it; 404 for a figure the
    book does not place."""
    placed = next((p for p in await service.placed(project_id) if p.figure.figure_key == figure_key), None)
    if placed is None:
        raise NotFound(f"figure {figure_key} is not placed in the book")
    figure = await service.save(
        project_id, figure_key, alt_text=body.alt_text, confirmed=body.confirmed, author_id=access.user.id
    )
    return _out(replace(placed, figure=figure), author=True)
