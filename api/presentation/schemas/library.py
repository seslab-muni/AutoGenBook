from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import ConfigDict, Field

from api.domain.models import BibStatus
from api.presentation.schemas.common import BaseSchema
from api.presentation.schemas.sources import CslItem
from engine.bibliography.library import MAX_LIBRARY_BYTES, MAX_LIBRARY_ENTRIES


class LibraryFile(BaseSchema):
    """An export as the person chose it: its name (which tells the format: `.bib`, `.json`,
    `.ris`; the content decides otherwise) and its text (UTF-8)."""

    model_config = ConfigDict(extra="forbid")

    file_name: str = Field(default="", max_length=255)
    text: str = Field(min_length=1, max_length=MAX_LIBRARY_BYTES)


class LibraryMatchOut(BaseSchema):
    source_id: uuid.UUID
    basis: Literal["doi", "isbn", "title", "file_name"]
    sure: bool


class LibrarySourceOut(BaseSchema):
    """The matched source as it is now."""

    id: uuid.UUID
    name: str
    bib_status: BibStatus
    bib_record: CslItem | None = None


class LibraryPreviewEntry(BaseSchema):
    index: int
    record: CslItem
    match: LibraryMatchOut | None = None
    source: LibrarySourceOut | None = None
    listed_entry_id: uuid.UUID | None = None


class LibraryPreview(BaseSchema):
    format: Literal["bibtex", "csljson", "ris"]
    skipped: int
    """Entries without a title."""
    unreadable: int
    """Entries that could not be read at all (the reading went on at the next one)."""
    entries: list[LibraryPreviewEntry]


class LibraryDecision(BaseSchema):
    model_config = ConfigDict(extra="forbid")

    index: int = Field(ge=0)
    source_id: uuid.UUID | None = None
    # The source's record status the author saw; a source whose record changed since is refused.
    expected_status: BibStatus | None = None


class LibraryImport(LibraryFile):
    decisions: list[LibraryDecision] = Field(max_length=MAX_LIBRARY_ENTRIES)


class LibraryImportResult(BaseSchema):
    updated: int
    listed: int
    already_listed: int


class LibraryEntryOut(BaseSchema):
    id: uuid.UUID
    record: CslItem
    created_at: datetime


class LibraryEntryList(BaseSchema):
    items: list[LibraryEntryOut]
