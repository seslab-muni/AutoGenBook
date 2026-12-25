"""Importing a reference library (issue #375): a BibTeX, CSL-JSON or RIS export from Zotero,
Citavi or similar, read and matched by the engine (`engine.bibliography.library`).

**Two steps, both from the same file.** `preview` reads it and proposes, per entry, the source it
is (an identifier both carry, or the title and year - sure; a title alike with a year missing or
different, or a file name - for the author to confirm) and what the source's record is now.
`apply` reads the same file again and does what the author decided per entry: give a source the
entry's record, or list the entry as "no file yet". Nothing a client sends is stored as a record:
the records come from reading the file on the server, so the two steps cannot disagree on them
except by the file changing in between (then the entry indexes are refused when out of range).

**A record from the library is the author's own**: the source's record becomes `manual` (source
`import`), which no resolving job overwrites, like a record the author typed.

**"No file yet"**: an entry that is no source of the project is kept as a `LibraryEntry` and is
not citable. The product cites from excerpts of uploaded sources and checks each citation
against them; a reference with no text cannot be checked, so it does not become citable by
being imported. Attaching a file to it (`POST /sources` with `libraryEntryId`) makes it a source
with this record. An entry already listed (same DOI or ISBN, or the same title and year) is not
listed twice.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

from api.application.sources import SourceService
from api.core.errors import NotFound, ValidationFailed
from api.domain.models import File, LibraryEntry, Source
from api.domain.ports import LibraryRepository
from engine.bibliography.library import (
    Library,
    LibraryMatch,
    SourceRef,
    UnreadableLibrary,
    match_library,
    parse_library,
)


@dataclass(frozen=True)
class PreviewEntry:
    index: int
    record: dict[str, Any]
    match: LibraryMatch
    source: tuple[Source, File] | None
    listed: uuid.UUID | None
    """The live "no file yet" entry this one already is, if any."""


@dataclass(frozen=True)
class Preview:
    format: str
    skipped: int
    entries: list[PreviewEntry]


@dataclass(frozen=True)
class Decision:
    index: int
    source_id: uuid.UUID | None
    """The source to give the entry's record; None: list it as "no file yet"."""


@dataclass(frozen=True)
class ImportResult:
    updated: int
    listed: int
    already_listed: int


def _read(text: str, file_name: str) -> Library:
    try:
        return parse_library(text, file_name=file_name)
    except UnreadableLibrary as exc:
        raise ValidationFailed(f"the file could not be read as a reference library: {exc}", code="library_unreadable") from exc


class LibraryService:
    def __init__(self, entries: LibraryRepository, sources: SourceService) -> None:
        self._entries = entries
        self._sources = sources

    async def _context(
        self, project_id: uuid.UUID, library: Library
    ) -> tuple[list[LibraryMatch], dict[str, tuple[Source, File]], list[uuid.UUID | None]]:
        pairs = await self._sources.list_all(project_id)
        by_id = {str(source.id): (source, file) for source, file in pairs}
        matches = match_library(
            library.entries,
            [SourceRef(str(s.id), s.bib_record, f.filename) for s, f in pairs],
        )
        listed_entries = await self._entries.list(project_id)
        listed = match_library(
            library.entries, [SourceRef(str(e.id), e.record, "") for e in listed_entries]
        )
        return matches, by_id, [uuid.UUID(m.source) if m.source and m.sure else None for m in listed]

    async def preview(self, project_id: uuid.UUID, *, file_name: str, text: str) -> Preview:
        library = _read(text, file_name)
        matches, by_id, listed = await self._context(project_id, library)
        return Preview(
            format=library.format,
            skipped=library.skipped,
            entries=[
                PreviewEntry(
                    index=index,
                    record=record,
                    match=matches[index],
                    source=by_id.get(matches[index].source or ""),
                    listed=listed[index],
                )
                for index, record in enumerate(library.entries)
            ],
        )

    async def apply(
        self,
        project_id: uuid.UUID,
        *,
        file_name: str,
        text: str,
        decisions: list[Decision],
        by: uuid.UUID,
    ) -> ImportResult:
        library = _read(text, file_name)
        if len({d.index for d in decisions}) != len(decisions):
            raise ValidationFailed("an entry is decided twice", code="library_decision_twice")
        targets = [d.source_id for d in decisions if d.source_id is not None]
        if len(set(targets)) != len(targets):
            raise ValidationFailed("two entries for one source", code="library_source_twice")
        for decision in decisions:
            if not 0 <= decision.index < len(library.entries):
                raise ValidationFailed(f"no entry {decision.index} in this file", code="library_entry_out_of_range")
        _, by_id, listed = await self._context(project_id, library)
        for source_id in targets:
            if str(source_id) not in by_id:
                raise NotFound(f"source {source_id} does not exist")
        updated = 0
        for decision in decisions:
            if decision.source_id is not None:
                await self._sources.update(
                    project_id,
                    decision.source_id,
                    {"bib_record": library.entries[decision.index]},
                    bib_origin="import",
                )
                updated += 1
        new = [d for d in decisions if d.source_id is None and listed[d.index] is None]
        if new:
            await self._entries.add_many(project_id, [library.entries[d.index] for d in new], created_by=by)
        return ImportResult(
            updated=updated,
            listed=len(new),
            already_listed=sum(1 for d in decisions if d.source_id is None) - len(new),
        )

    async def entries(self, project_id: uuid.UUID) -> list[LibraryEntry]:
        return await self._entries.list(project_id)

    async def _entry(self, project_id: uuid.UUID, entry_id: uuid.UUID) -> LibraryEntry:
        entry = await self._entries.get(project_id, entry_id)
        if entry is None:
            raise NotFound(f"library entry {entry_id} does not exist", code="library_entry_not_found")
        return entry

    async def remove(self, project_id: uuid.UUID, entry_id: uuid.UUID) -> None:
        await self._entry(project_id, entry_id)
        if not await self._entries.remove(entry_id):
            raise NotFound(f"library entry {entry_id} does not exist", code="library_entry_not_found")

    async def attach(
        self, project_id: uuid.UUID, entry_id: uuid.UUID, *, file_id: uuid.UUID, requested_by: uuid.UUID, **source: Any
    ) -> tuple[Source, File]:
        """The file becomes a source with the entry's record; the entry leaves the list in the
        same commit (`SourceService.add` commits it), then names its source."""
        entry = await self._entry(project_id, entry_id)
        if not await self._entries.remove(entry.id, commit=False):
            raise NotFound(f"library entry {entry_id} does not exist", code="library_entry_not_found")
        attached = await self._sources.add(
            project_id, file_id=file_id, requested_by=requested_by, bib_record=entry.record, **source
        )
        await self._entries.link(entry.id, attached[0].id)
        return attached
