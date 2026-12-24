"""Search in the book (issue #292)."""

from __future__ import annotations

import uuid
from typing import Literal

from pydantic import Field

from api.presentation.schemas.common import BaseSchema


class BookSearchRequest(BaseSchema):
    query: str = Field(max_length=500, description="What the author is looking for, in any words.")
    limit: int = Field(default=20, ge=1, le=50)


class BookSearchResult(BaseSchema):
    """One passage (a paragraph, a list, a table, ...) of a section."""

    node_id: uuid.UUID
    section_number: str
    title: str
    start: int = Field(description="Offset of the passage in the section's `contentMarkdown`, in UTF-16 code units.")
    end: int
    snippet: str = Field(description="The passage's plain text, cut around its best part.")
    score: float = Field(description="Rank score; higher is better (results come in rank order).")
    match: Literal["exact", "meaning", "both"] = Field(
        description="`exact`: every query word occurs in the passage (in some form); "
        "`meaning`: only the embeddings found it; `both`."
    )


class BookSearchIndex(BaseSchema):
    state: Literal["ready", "building", "unavailable"] = Field(
        description="`ready`: every section is indexed; `building`: some are not yet (results come from "
        "what is); `unavailable`: no meaning search (no usable LLM key, or the embedding request "
        "failed) - results come from the word index alone."
    )
    sections: int = Field(description="Sections with text.")
    indexed: int = Field(description="Of those, the sections indexed as they are now.")


class BookSearchResponse(BaseSchema):
    results: list[BookSearchResult]
    index: BookSearchIndex
