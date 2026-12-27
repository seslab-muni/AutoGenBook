"""Text alternatives of the figures a book places (issue #459)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import ConfigDict, Field

from api.presentation.schemas.common import BaseSchema


class PlacedFigure(BaseSchema):
    """A figure the book places: its key (`/figures/{key}/image`), the section that places it,
    the caption that section prints, the sentence of the book that refers to it (`▣` stands
    for the reference), and its text alternative: `altState` `none`, `drafted` (the system's,
    unconfirmed) or `confirmed` (a person confirmed, corrected or wrote it); `altDrafted`: the
    system drafted it."""

    key: str
    figure_id: uuid.UUID
    source_id: uuid.UUID
    node_id: uuid.UUID
    section_number: str
    section_title: str
    caption: str
    sentence: str
    is_table: bool
    alt_text: str | None = None
    alt_state: Literal["none", "drafted", "confirmed"]
    alt_drafted: bool
    alt_at: datetime | None = None


class PlacedFigures(BaseSchema):
    items: list[PlacedFigure]
    unconfirmed: int
    """Placed pictures (not rebuilt tables) whose text alternative is not confirmed."""


class AltTextUpdate(BaseSchema):
    """`altText`: the text alternative (empty: none); `confirmed`: the person confirms it. Changing
    the words confirms them too."""

    model_config = ConfigDict(extra="forbid")

    alt_text: str | None = Field(default=None, max_length=600)
    confirmed: bool = False


class AltTextRunRequestIn(BaseSchema):
    """Request body of `POST /projects/{id}/alt-text-runs`: the figures to draft (keys); omitted =
    every placed figure without a confirmed text alternative."""

    model_config = ConfigDict(extra="forbid")

    figure_keys: list[str] | None = Field(default=None, max_length=200)
