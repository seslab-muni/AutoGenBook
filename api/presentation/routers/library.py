"""Importing a reference library (issue #375): preview the matches, import what the author
decided, and the entries that are no source yet ("no file yet")."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Response, status

from api.application.access import Capability, ProjectAccess
from api.application.library import Decision, LibraryService
from api.domain.models import LibraryEntry
from api.presentation.access import project_rule
from api.presentation.routers.sources import get_library_service
from api.presentation.schemas.library import (
    LibraryEntryList,
    LibraryEntryOut,
    LibraryFile,
    LibraryImport,
    LibraryImportResult,
    LibraryMatchOut,
    LibraryPreview,
    LibraryPreviewEntry,
    LibrarySourceOut,
)
from api.presentation.schemas.sources import CslItem

router = APIRouter(prefix="/projects/{project_id}/library", tags=["library"])


def entry_out(entry: LibraryEntry) -> LibraryEntryOut:
    return LibraryEntryOut(id=entry.id, record=CslItem.model_validate(entry.record), created_at=entry.created_at)


@router.post("/preview", response_model=LibraryPreview)
async def preview_library(
    project_id: uuid.UUID,
    body: LibraryFile,
    service: LibraryService = Depends(get_library_service),
    access: ProjectAccess = Depends(project_rule(Capability.sources)),
) -> LibraryPreview:
    """Read an export (BibTeX, CSL-JSON, RIS; up to 10 MB and 5000 entries) and propose, per
    entry with a title, the source it is: `basis` `doi`/`isbn`/`title` with `sure` (the same
    identifier, or the title and the same year), or not sure (a year missing or different, a
    title only alike, a source's file name) - for the author to confirm. `source` is the
    matched source as it is now; `listedEntryId` an entry already listed as "no file yet".
    `skipped` counts entries without a title, `unreadable` entries that could not be read.
    Nothing is stored. `422 library_unreadable`."""
    preview = await service.preview(project_id, file_name=body.file_name, text=body.text)
    return LibraryPreview(
        format=preview.format,  # type: ignore[arg-type]
        skipped=preview.skipped,
        unreadable=preview.unreadable,
        entries=[
            LibraryPreviewEntry(
                index=entry.index,
                record=CslItem.model_validate(entry.record),
                match=(
                    LibraryMatchOut(source_id=uuid.UUID(entry.match.source), basis=entry.match.basis, sure=entry.match.sure)
                    if entry.match.source and entry.match.basis
                    else None
                ),
                source=(
                    LibrarySourceOut(
                        id=entry.source[0].id,
                        name=entry.source[1].filename,
                        bib_status=entry.source[0].bib_status,
                        bib_record=CslItem.model_validate(entry.source[0].bib_record) if entry.source[0].bib_record else None,
                    )
                    if entry.source is not None
                    else None
                ),
                listed_entry_id=entry.listed,
            )
            for entry in preview.entries
        ],
    )


@router.post("/import", response_model=LibraryImportResult)
async def import_library(
    project_id: uuid.UUID,
    body: LibraryImport,
    service: LibraryService = Depends(get_library_service),
    access: ProjectAccess = Depends(project_rule(Capability.sources)),
) -> LibraryImportResult:
    """The same file again, with the author's decisions by entry `index`: `sourceId` gives that
    source the entry's record (the author's own: `manual`, `bibSource` `import`), none lists the
    entry as "no file yet" (not again when it already is). Entries not named are left out.
    `expectedStatus`: the source's `bibStatus` the author saw - `409 library_source_changed`
    when it is not that any more. One transaction. `422 library_unreadable`,
    `library_entry_out_of_range`, `library_decision_twice`, `library_source_twice`,
    `library_full` (5000 entries without a file per project); `404` for a source not in the
    project."""
    result = await service.apply(
        project_id,
        file_name=body.file_name,
        text=body.text,
        decisions=[
            Decision(index=d.index, source_id=d.source_id, expected_status=d.expected_status) for d in body.decisions
        ],
        by=access.user_id,
    )
    return LibraryImportResult(updated=result.updated, listed=result.listed, already_listed=result.already_listed)


@router.get("", response_model=LibraryEntryList)
async def list_library_entries(
    project_id: uuid.UUID,
    service: LibraryService = Depends(get_library_service),
    access: ProjectAccess = Depends(project_rule(Capability.read)),
) -> LibraryEntryList:
    """The imported entries no source is yet ("no file yet"), oldest first. Not citable until a
    file is attached (`POST /sources` with `libraryEntryId`)."""
    return LibraryEntryList(items=[entry_out(entry) for entry in await service.entries(project_id)])


@router.delete("/{entry_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_library_entry(
    project_id: uuid.UUID,
    entry_id: uuid.UUID,
    service: LibraryService = Depends(get_library_service),
    access: ProjectAccess = Depends(project_rule(Capability.sources)),
) -> Response:
    """Remove an entry from the list (soft delete). `404 library_entry_not_found`."""
    await service.remove(project_id, entry_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
