from __future__ import annotations

import uuid
from dataclasses import replace as dataclass_replace
from datetime import datetime, timezone
from typing import Any

from api.application.bibliography import legacy_fields, lookup, verified_lookup_source
from api.application.source_jobs import SourceJobRegistry
from api.core.errors import Conflict, NotFound, ValidationFailed
from api.domain.models import (
    BibStatus,
    File,
    Source,
    SourceJob,
    SourceScope,
    SourceStatus,
    SourceType,
)
from api.domain.ports import (
    FileRepository,
    OutlineRepository,
    ProjectRepository,
    SourceFigureRepository,
    SourceJobRepository,
    SourceRepository,
)
from api.infrastructure.cli.book_command import kb_source_id
from engine.bibliography import Resolver, ResolveResult, normalize_item

# Mirrors the frontend mock's `EXTENSION_SOURCE_TYPE` (app/src/mocks/handlers.ts) and
# the extensions the CLI's knowledge base indexes (`FileService.KB_ELIGIBLE_EXTENSIONS`).
_EXTENSION_SOURCE_TYPE: dict[str, SourceType] = {
    ".pdf": SourceType.pdf,
    ".docx": SourceType.doc,
    ".pptx": SourceType.ppt,
    ".md": SourceType.md,
    ".txt": SourceType.txt,
    ".png": SourceType.image,
    ".jpg": SourceType.image,
    ".jpeg": SourceType.image,
    ".webp": SourceType.image,
    ".gif": SourceType.image,
}


def _infer_source_type(filename: str) -> SourceType:
    dot = filename.rfind(".")
    extension = filename[dot:].lower() if dot != -1 else ""
    return _EXTENSION_SOURCE_TYPE.get(extension, SourceType.notes)


class SourceService:
    def __init__(
        self,
        project_repository: ProjectRepository,
        file_repository: FileRepository,
        source_repository: SourceRepository,
        source_job_repository: SourceJobRepository,
        job_registry: SourceJobRegistry,
        *,
        max_job_attempts: int,
        outline_repository: OutlineRepository | None = None,
        figure_repository: SourceFigureRepository | None = None,
    ) -> None:
        self._projects = project_repository
        self._files = file_repository
        self._sources = source_repository
        self._jobs = source_job_repository
        self._registry = job_registry
        self._max_job_attempts = max_job_attempts
        self._outline = outline_repository
        self._figures = figure_repository

    async def _require_project(self, project_id: uuid.UUID) -> None:
        project = await self._projects.get(project_id)
        if project is None:
            raise NotFound(f"project {project_id} does not exist")

    async def _require_file(self, file_id: uuid.UUID) -> File:
        file = await self._files.get(file_id)
        if file is None:
            raise NotFound(f"file {file_id} does not exist")
        return file

    async def add(
        self,
        project_id: uuid.UUID,
        *,
        file_id: uuid.UUID,
        source_type: SourceType | None = None,
        authors: str | None = None,
        year: str | None = None,
        doi: str | None = None,
        url: str | None = None,
        description: str | None = None,
        own_work: bool = False,
        requested_by: uuid.UUID | None = None,
        bib_record: dict[str, Any] | None = None,
    ) -> tuple[Source, File]:
        """Attach the upload `file_id`; its upload-time jobs run on
        `requested_by`'s key (issue #341). `bib_record` (an imported library
        entry's, issue #375) becomes the source's record as the user's own
        (`manual`, source `import`), and no `bibliography` job resolves it.
        Commits whatever the session holds with it (the caller's change that
        belongs to the same step)."""
        await self._require_project(project_id)
        file = await self._require_file(file_id)
        if not file.kb_eligible:
            raise ValidationFailed(
                f"file {file_id} is not eligible for the knowledge base "
                f"(kbEligible=false for '{file.filename}')"
            )
        existing = await self._sources.get_by_project_and_file(project_id, file_id)
        if existing is not None:
            raise Conflict(f"file {file_id} is already attached to project {project_id}")

        source = Source(
            id=uuid.uuid4(),
            project_id=project_id,
            file_id=file_id,
            source_type=source_type or _infer_source_type(file.filename),
            authors=authors,
            year=year,
            doi=doi,
            url=url,
            description=description,
            chunks_count=None,
            status=SourceStatus.ready,
            created_at=datetime.now(timezone.utc),
            deleted_at=None,
            own_work=own_work,
        )
        if bib_record is not None:
            for field_name, value in self._bib_changes(bib_record, source, file, origin="import").items():
                setattr(source, field_name, value)
        # The source and its upload-time jobs commit together.
        source = await self._sources.add(source, commit=False)
        for handler in self._registry.applicable(source, file):
            job, _created = await self._enqueue(
                source, handler.kind, commit=False, requested_by=requested_by
            )
            source.jobs.append(job)
        await self._jobs.commit()
        return source, file

    async def enqueue_job(
        self,
        project_id: uuid.UUID,
        source_id: uuid.UUID,
        kind: str,
        *,
        requested_by: uuid.UUID | None = None,
    ) -> tuple[SourceJob, bool]:
        """Queue `kind` for the source again, or return its active job; the
        flag says whether a new job was queued."""
        source, file = await self.get(project_id, source_id)
        handler = self._registry.get(kind)
        if handler is None:
            raise ValidationFailed(f"unknown source job kind '{kind}'")
        if not handler.applies_to(source, file):
            raise ValidationFailed(f"source job kind '{kind}' does not apply to '{file.filename}'")
        return await self._enqueue(source, kind, commit=True, requested_by=requested_by)

    async def _enqueue(
        self, source: Source, kind: str, *, commit: bool, requested_by: uuid.UUID | None
    ) -> tuple[SourceJob, bool]:
        return await self._jobs.enqueue(
            project_id=source.project_id,
            source_id=source.id,
            kind=kind,
            max_attempts=self._max_job_attempts,
            commit=commit,
            requested_by=requested_by,
        )

    async def _pair_with_files(self, sources: list[Source]) -> list[tuple[Source, File]]:
        # One batched `SELECT ... WHERE id IN (...)` each for the files and
        # the latest jobs instead of one per source (issue #51) -
        # `list_all` in particular runs on every citations render and on a
        # project's `duplicate`.
        files_by_id = await self._files.get_many(
            [source.file_id for source in sources if source.file_id is not None]
        )
        source_ids = [source.id for source in sources]
        jobs_by_source = await self._jobs.latest_for_sources(source_ids)
        figures_by_source = (
            await self._figures.kept_counts(source_ids) if self._figures is not None else {}
        )
        pairs = []
        for source in sources:
            file = files_by_id.get(source.file_id) if source.file_id is not None else None
            if file is None:
                raise NotFound(f"file {source.file_id} does not exist")
            source.jobs = jobs_by_source.get(source.id, [])
            source.figures_count = figures_by_source.get(source.id, 0)
            pairs.append((source, file))
        return pairs

    async def list(
        self, project_id: uuid.UUID, *, limit: int, offset: int
    ) -> tuple[list[tuple[Source, File]], int]:
        await self._require_project(project_id)
        sources, total = await self._sources.list(project_id, limit, offset)
        rows = await self._pair_with_files(sources)
        return rows, total

    async def list_all(self, project_id: uuid.UUID) -> list[tuple[Source, File]]:
        # Every live source of a project, unpaginated (citations render,
        # project duplicate); the caller has already resolved the project, so
        # no existence check here.
        sources = await self._sources.list_all(project_id)
        return await self._pair_with_files(sources)

    async def count(self, project_id: uuid.UUID) -> int:
        # The `sourcesCount` of a `Project` response; the caller has already
        # resolved the project.
        return await self._sources.count(project_id)

    async def get(self, project_id: uuid.UUID, source_id: uuid.UUID) -> tuple[Source, File]:
        await self._require_project(project_id)
        source = await self._sources.get(project_id, source_id)
        if source is None:
            raise NotFound(f"source {source_id} does not exist")
        [pair] = await self._pair_with_files([source])
        return pair

    async def lock_statuses(self, project_id: uuid.UUID, source_ids: list[uuid.UUID]) -> dict[uuid.UUID, BibStatus]:
        """See `SourceRepository.lock_statuses`."""
        return await self._sources.lock_statuses(project_id, source_ids)

    async def update(
        self,
        project_id: uuid.UUID,
        source_id: uuid.UUID,
        changes: dict[str, Any],
        *,
        lookup_token: str | None = None,
        lookup_secret: str | None = None,
        bib_origin: str = "user",
        commit: bool = True,
    ) -> tuple[Source, File]:
        """Apply a PATCH (`bib_origin`: `import` for a record from a reference library). `bib_record` (a CSL-JSON item, or None to clear it)
        sets the record as the user's own (`manual`, source `user`, its `id`
        the source's `kbSourceId`) and mirrors it into the legacy fields,
        which win over legacy values sent in the same request. A record saved
        exactly as an identifier lookup returned it (`lookup_token`, checked
        with `lookup_secret`) stays `verified`, its source the identifier."""
        source, file = await self.get(project_id, source_id)
        changes = dict(changes)
        if "bib_record" in changes:
            changes.update(
                self._bib_changes(
                    changes.pop("bib_record"), source, file, lookup_token, lookup_secret, origin=bib_origin
                )
            )
        for field_name, value in changes.items():
            setattr(source, field_name, value)
        updated = await self._sources.update(source, fields=changes.keys(), commit=commit)
        updated.jobs = source.jobs
        updated.figures_count = source.figures_count
        return updated, file

    @staticmethod
    def _bib_changes(
        record: dict[str, Any] | None,
        source: Source,
        file: File,
        lookup_token: str | None = None,
        lookup_secret: str | None = None,
        *,
        origin: str = "user",
    ) -> dict[str, Any]:
        if record is None:
            return {"bib_record": None, "bib_status": BibStatus.missing, "bib_source": None, "bib_resolved_at": None}
        record_id = kb_source_id(source.id, file.filename)
        item = normalize_item(record, id=record_id)
        if not item.get("title"):
            raise ValidationFailed("a bibliographic record needs a title")
        looked_up = (
            verified_lookup_source(lookup_secret, record_id, item, lookup_token)
            if lookup_token and lookup_secret
            else None
        )
        return {
            "bib_record": item,
            "bib_status": BibStatus.verified if looked_up else BibStatus.manual,
            "bib_source": looked_up or origin,
            "bib_resolved_at": datetime.now(timezone.utc),
            **legacy_fields(item),
        }

    async def confirm_bibliography(
        self, project_id: uuid.UUID, source_id: uuid.UUID, resolved_at: datetime
    ) -> tuple[Source, File]:
        """The `suggested` record stored at `resolved_at` (the one the user
        saw) becomes the user's (`manual`); 409 when the record is not
        suggested or was re-resolved since."""
        source, _file = await self.get(project_id, source_id)
        if source.bib_status is not BibStatus.suggested:
            raise Conflict(
                f"only a suggested bibliographic record can be confirmed (this one is {source.bib_status.value})",
                code="bib_not_suggested",
            )
        if not await self._sources.confirm_bibliography(project_id, source_id, resolved_at):
            raise Conflict(
                "the suggested record changed since it was shown; review it again",
                code="bib_changed",
            )
        return await self.get(project_id, source_id)

    async def lookup_bibliography(
        self, project_id: uuid.UUID, source_id: uuid.UUID, resolver: Resolver, **identifier: str | None
    ) -> ResolveResult:
        """The record for a pasted identifier or BibTeX entry with the
        source's `kbSourceId` as its `id`; nothing is stored."""
        source, file = await self.get(project_id, source_id)
        return await lookup(resolver, record_id=kb_source_id(source.id, file.filename), **identifier)

    async def remove(self, project_id: uuid.UUID, source_id: uuid.UUID) -> None:
        # Soft delete: the row stays around (for audit, and so `is_referenced`
        # can tell a truly-active reference apart from a removed one) but
        # disappears from `get`/`list`/`list_all`/`count`, which all filter
        # `deleted_at IS NULL`. `file_id` is also nulled out here: the FK on
        # `project_sources.file_id` is `ON DELETE RESTRICT`, so as long as a
        # soft-deleted row keeps pointing at the file, Postgres still refuses
        # to delete that file even though `is_referenced` (correctly) no
        # longer counts this row as a reference - detaching the FK here is
        # what actually makes the file deletable again, not just makes it
        # look deletable to the application.
        source, _file = await self.get(project_id, source_id)
        source.deleted_at = datetime.now(timezone.utc)
        source.file_id = None
        await self._sources.update(source)
        await self._jobs.cancel_for_source(source_id)
        await self._prune_from_outline(project_id, source_id)

    async def _prune_from_outline(self, project_id: uuid.UUID, source_id: uuid.UUID) -> None:
        """Drop a detached source from every outline node's `source_ids`
        (issue #138). A node left with none falls back to `inherit` rather
        than a `selected` scope that would search nothing."""
        if self._outline is None:
            return
        now = datetime.now(timezone.utc)
        for node in await self._outline.list(project_id):
            if source_id not in node.source_ids:
                continue
            remaining = [sid for sid in node.source_ids if sid != source_id]
            scope = node.source_scope if remaining else SourceScope.INHERIT
            await self._outline.update(
                dataclass_replace(node, source_ids=remaining, source_scope=scope, updated_at=now),
                fields=("source_ids", "source_scope"),
            )
