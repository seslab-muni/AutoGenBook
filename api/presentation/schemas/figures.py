from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import Field

from api.domain.models import SourceFigure as SourceFigureDomain
from api.presentation.schemas.common import BaseSchema


class SourceFigure(BaseSchema):
    """A figure mined from a source (issue #187). `key` is the engine's figure
    id, what generated Markdown refers to (`fig:<key>`) and what the image
    route takes. `caption` is the user's caption when they set one, else the
    source's own (`originalCaption`). `excludeReason`: `user` when the user set
    the figure aside, else why the miner did (`repeated`, `duplicate`,
    `blank`, `decorative`, `small`). `table`: a table picture rebuilt as a
    table, its rows (header first) as the book prints them; empty for every
    other figure and for a table printed as its picture."""

    id: uuid.UUID
    source_id: uuid.UUID
    key: str
    locator: str
    number: int | None = None
    label: str
    caption: str
    original_caption: str
    description: str
    kind: str
    width: int
    height: int
    excluded: bool
    exclude_reason: str | None = None
    updated_at: datetime
    table: list[list[str]] = []


class SourceFigureUpdate(BaseSchema):
    """`caption`: a blank caption or `null` restores the source's own.
    `excluded`: `null` leaves it unchanged."""

    caption: str | None = Field(default=None, max_length=2000)
    excluded: bool | None = None


def figure_to_schema(figure: SourceFigureDomain) -> SourceFigure:
    return SourceFigure(
        id=figure.id,
        source_id=figure.source_id,
        key=figure.figure_key,
        locator=figure.locator,
        number=figure.number,
        label=figure.label,
        caption=figure.effective_caption,
        original_caption=figure.caption_original,
        description=figure.description,
        kind=figure.kind,
        width=figure.width,
        height=figure.height,
        excluded=figure.excluded,
        exclude_reason=figure.exclude_reason,
        updated_at=figure.updated_at,
        table=figure.table_rows,
    )
