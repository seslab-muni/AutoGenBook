"""Importing a reference library (issue #375): a BibTeX, CSL-JSON or RIS export from Zotero,
Citavi or similar, read and matched by the engine (`engine.bibliography.library`).

**Two steps, both from the same file.** `preview` reads it and proposes, per entry, the source it
is (sure, or for the author to confirm) and what the source's record is now. `apply` reads the
same file again and does what the author decided per entry: give a source the entry's record, or
list the entry as "no file yet". Nothing a client sends is stored as a record: the records come
from reading the file on the server. Reading and matching run in a worker thread, so a large
file does not hold up other requests.

**A record from the library is the author's own**: the source's record becomes `manual` (source
`import`), which no resolving job overwrites, like a record the author typed. A decision names
the record status the author saw (`expected_status`); a source whose record changed since (a
lookup finished meanwhile) is refused (`409 library_source_changed`), and the whole import is
one transaction.

**"No file yet"**: an entry that is no source of the project is kept as a `LibraryEntry` and is
not citable. The product cites from excerpts of uploaded sources and checks each citation
against them; a reference with no text cannot be checked, so it does not become citable by
being imported. Attaching a file to it (`POST /sources` with `libraryEntryId`) makes it a source
with this record; an entry whose record goes to a source through an import leaves the list too.
An entry already listed (`reference_key`: the same DOI or ISBN, or the same title, year and first
author) is not listed twice - imports into one project take turns, so not by two at once either;
a project keeps at most `MAX_LIBRARY_ENTRIES` of them.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

from starlette.concurrency import run_in_threadpool

from api.application.sources import SourceService
from api.core.errors import Conflict, NotFound, ValidationFailed
from api.domain.models import BibStatus, File, LibraryEntry, Source
from api.domain.ports import LibraryRepository
from engine.bibliography.library import (
    MAX_LIBRARY_ENTRIES,
    Library,
    LibraryMatch,
    SourceRef,
    UnreadableLibrary,
    match_library,
    parse_library,
    reference_key,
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
    unreadable: int
    entries: list[PreviewEntry]


@dataclass(frozen=True)
class Decision:
    index: int
    source_id: uuid.UUID | None
    """The source to give the entry's record; None: list it as "no file yet"."""
    expected_status: BibStatus | None = None
    """The source's record status the author saw; None: not checked."""


@dataclass(frozen=True)
class ImportResult:
    updated: int
    listed: int
    already_listed: int


def _read(text: str, file_name: str) -> Library:
    try:
        return parse_library(text, file_name=file_name)
    except UnreadableLibrary as exc:
        raise ValidationFailed(
            f"the file could not be read as a reference library: {exc}", code="library_unreadable"
        ) from exc


def _listed_index(entries: list[LibraryEntry]) -> dict[tuple[str, str], uuid.UUID]:
    return {reference_key(entry.record): entry.id for entry in entries}


class LibraryService:
    def __init__(self, entries: LibraryRepository, sources: SourceService) -> None:
        self._entries = entries
        self._sources = sources

    async def preview(self, project_id: uuid.UUID, *, file_name: str, text: str) -> Preview:
        library = await run_in_threadpool(_read, text, file_name)
        pairs = await self._sources.list_all(project_id)
        by_id = {str(source.id): (source, file) for source, file in pairs}
        refs = [SourceRef(str(s.id), s.bib_record, f.filename) for s, f in pairs]
        matches = await run_in_threadpool(match_library, library.entries, refs)
        listed = _listed_index(await self._entries.list(project_id))
        return Preview(
            format=library.format,
            skipped=library.skipped,
            unreadable=library.unreadable,
            entries=[
                PreviewEntry(
                    index=index,
                    record=record,
                    match=matches[index],
                    source=by_id.get(matches[index].source or ""),
                    listed=listed.get(reference_key(record)),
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
        library = await run_in_threadpool(_read, text, file_name)
        if len({d.index for d in decisions}) != len(decisions):
            raise ValidationFailed("an entry is decided twice", code="library_decision_twice")
        targets = [d.source_id for d in decisions if d.source_id is not None]
        if len(set(targets)) != len(targets):
            raise ValidationFailed("two entries for one source", code="library_source_twice")
        for decision in decisions:
            if not 0 <= decision.index < len(library.entries):
                raise ValidationFailed(f"no entry {decision.index} in this file", code="library_entry_out_of_range")
        # Locked until the commit: another import of this project waits (no entry listed twice),
        # and a lookup job cannot store a record in between. The listed entries are read after
        # the lock, which under READ COMMITTED (the engine's isolation) sees what the previous
        # import committed.
        await self._entries.lock_project(project_id)
        statuses = await self._sources.lock_statuses(project_id, targets)
        for decision in decisions:
            if decision.source_id is None:
                continue
            status = statuses.get(decision.source_id)
            if status is None:
                raise NotFound(f"source {decision.source_id} does not exist")
            if decision.expected_status is not None and status != decision.expected_status:
                raise Conflict(
                    f"the record of source {decision.source_id} changed since the preview",
                    code="library_source_changed",
                )
        live = await self._entries.list(project_id)
        listed = _listed_index(live)
        new: list[dict[str, Any]] = []
        seen: set[tuple[str, str]] = set()
        already = 0
        for decision in decisions:
            if decision.source_id is not None:
                continue
            record = library.entries[decision.index]
            key = reference_key(record)
            if key in listed or key in seen:
                already += 1
                continue
            seen.add(key)
            new.append(record)
        if len(live) + len(new) > MAX_LIBRARY_ENTRIES:
            raise ValidationFailed(
                f"a project keeps at most {MAX_LIBRARY_ENTRIES} entries without a file", code="library_full"
            )
        # One transaction: every record given, every entry listed, or nothing.
        for decision in decisions:
            if decision.source_id is None:
                continue
            record = library.entries[decision.index]
            await self._sources.update(
                project_id, decision.source_id, {"bib_record": record}, bib_origin="import", commit=False
            )
            # It has a file now: a listed entry that is this reference leaves the list.
            entry_id = listed.get(reference_key(record))
            if entry_id is not None:
                await self._entries.remove(entry_id, source_id=decision.source_id, commit=False)
        await self._entries.add_many(project_id, new, created_by=by, commit=False)
        await self._entries.commit()
        return ImportResult(updated=len(targets), listed=len(new), already_listed=already)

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
