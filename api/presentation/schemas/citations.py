"""Citation styles and the project's rendered citations (issue #176)."""

from __future__ import annotations

import uuid
from typing import Annotated, Literal

from pydantic import AfterValidator

from api.domain.models import BibStatus
from api.presentation.schemas.common import BaseSchema
from engine.assemble.styles import UnknownStyle, get_style

CitationFormat = Literal["numeric", "author-date", "author", "note", "label"]


def _citation_style(value: str) -> str:
    """A shipped CSL style id; an alias (`harvard`, `numeric`, ...) is stored
    as the style it names."""
    if not value.strip():
        raise ValueError("must not be empty; null selects the language's default style")
    try:
        return get_style(value).id
    except UnknownStyle as exc:
        raise ValueError(str(exc)) from None


CitationStyleId = Annotated[str, AfterValidator(_citation_style)]


class CitationStyle(BaseSchema):
    id: str
    title: str
    format: CitationFormat


class RenderedCitation(BaseSchema):
    markdown: str
    text: str


class BibliographyEntry(BaseSchema):
    # The CSL item id: a KB source's `kbSourceId`, a web reference's key, or
    # `unresolved:<marker>` for a marker no source answers.
    kb_source_id: str
    # The project source the entry is, None for a web reference, an
    # unresolved marker or a source no longer in the project.
    source_id: uuid.UUID | None = None
    label: str  # `[1]` / `1.` in numbered styles, empty otherwise
    markdown: str
    text: str
    status: BibStatus | None = None


class UnresolvedCitation(BaseSchema):
    key: str
    node_ids: list[uuid.UUID]


class ProjectCitations(BaseSchema):
    style: CitationStyle
    language: str
    # Cluster signature (the marker keys of one citation, `|`-joined as
    # written) -> the cluster rendered in `style`, numbered in outline order.
    clusters: dict[str, RenderedCitation]
    bibliography: list[BibliographyEntry]
    unresolved: list[UnresolvedCitation]
