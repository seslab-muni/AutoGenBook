from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from api.presentation.schemas.common import BaseSchema


class DraftOut(BaseSchema):
    """A run that wrote the section: when, who started it, with which model, how many review
    rounds looked at it and how many of them changed it, and the sources its text cites (for
    the newest draft)."""

    run_id: uuid.UUID | None = None
    at: datetime | None = None
    started_by: str | None = None
    model: str | None = None
    review_rounds: int = 0
    revised_rounds: int = 0
    sources: list[str] = []


class AcceptedSuggestionOut(BaseSchema):
    accepted_by: str | None = None
    requested_by: str | None = None
    model: str | None = None
    at: datetime


class SectionProvenance(BaseSchema):
    """How one section's text came to be. `origin`: `system` (a run drafted it), `assistant`
    (only accepted copilot suggestions wrote it), `people` (written by people, no draft),
    `unknown` (its text predates the record)."""

    node_id: uuid.UUID
    number: str
    title: str
    origin: Literal["system", "assistant", "people", "unknown"]
    drafts: list[DraftOut]
    changed_after_draft: bool
    editors: list[str]
    suggestions: list[AcceptedSuggestionOut]
    commenters: list[str]


class AiUseFacts(BaseSchema):
    """The book's record summed: what the export's statement says (counts of sections, never
    shares of authorship)."""

    sections: int
    drafted: int
    revised: int
    edited: int
    by_people: int
    by_assistant: int
    unknown: int
    suggestions: int
    runs: int
    """Generation runs that wrote text into the project (also before the record began)."""
    web: bool
    """A drafting run also searched the web."""
    models: list[str]
    editors: int
    """People whose changes are in the text."""
    commenters: int
    digests: int = 0
    """Chapter summaries with key terms the system drafted, counted when the exports print them."""
    digests_edited: int = 0
    """Of those, the ones people changed after the system's draft."""
    alts: int = 0
    """Placed figures whose text alternative the system drafted."""
    alts_confirmed: int = 0
    """Of those, the ones people confirmed or corrected: the only ones exports print and declare."""


class DigestProvenance(BaseSchema):
    """How one chapter's summary and key terms came to be (issue #449). `origin`: `system` (a
    run's draft, unchanged) or `people` (a person's text)."""

    node_id: uuid.UUID
    number: str
    title: str
    origin: Literal["system", "people"]
    drafts: list[DraftOut]
    editors: list[str]


class BookProvenance(BaseSchema):
    sections: list[SectionProvenance]
    digests: list[DigestProvenance] = []
    facts: AiUseFacts
    language: str
    statement: list[str]
    """The statement as an export writes it: Markdown paragraphs, the first an unnumbered heading."""
    enabled: bool
    """Whether the project's exports carry the statement (project setting `aiStatement`)."""
