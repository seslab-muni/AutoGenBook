"""Figures mined from sources (issue #187): what users see and edit, how a
re-mine merges with their edits, and how a run gets them.

The `figures` source job (`api.application.figure_job`) mines a source with
`python -m engine.figures` and stores the result through `merge_mined`; users
list, search, re-caption and exclude figures through `FigureService`; a run's
work directory gets them back as the engine's sidecar
(`kb/<source uuid>/.figures/`, see `engine/figures/kb.py`) from
`stage_figures`, so the engine uses exactly what users saw, with their edits,
instead of mining again.
"""

from __future__ import annotations

import asyncio
import logging
import mimetypes
import shutil
import uuid
from collections.abc import AsyncIterator, Sequence
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any, Literal

from engine.figures.kb import SIDECAR_DIR
from engine.figures.mine import MANIFEST, MINER_VERSION, SourceFigures
from engine.figures.types import FigureRecord
from engine.util.fs import atomic_write_json

from api.core.errors import NotFound
from api.domain.models import USER_EXCLUDED, SourceFigure
from api.domain.ports import (
    FileStorage,
    ProjectRepository,
    SourceFigureRepository,
    SourceRepository,
)

logger = logging.getLogger(__name__)

ImageSize = Literal["thumb", "full"]


def merge_mined(
    existing: Sequence[SourceFigure],
    mined: SourceFigures,
    *,
    project_id: uuid.UUID,
    source_id: uuid.UUID,
    storage_keys: dict[str, tuple[str, str]],
    now: datetime,
) -> list[SourceFigure]:
    """The rows to save after mining a source again: one per mined figure
    (matched by `figure_key`, so a figure keeps the user's caption and
    exclusion, and a soft-deleted one that comes back is revived), and the
    active rows the miner no longer finds, soft-deleted. `storage_keys` maps
    figure id -> (image key, thumbnail key). A description the miner did not
    produce this time (no vision model at upload) is kept while the image is
    the same. For rows that already exist only the miner's columns are
    saved (`SourceFigureRepository.save_many`), so a user edit made while the
    source was being mined stays."""
    by_key: dict[str, SourceFigure] = {}
    for row in existing:  # oldest first: the newest row of a key wins
        by_key[row.figure_key] = row
    rows: list[SourceFigure] = []
    for record in mined.figures:
        previous = by_key.pop(record.id, None)
        image_key, thumb_key = storage_keys[record.id]
        same_image = previous is not None and previous.sha256 == record.sha256
        kind = record.kind or (previous.kind if same_image and previous is not None else "")
        # Rows follow the miner like the description, and only ever for a table.
        keep_rows = same_image and previous is not None and not record.extra.get("table") and kind == "table"
        rows.append(SourceFigure(
            id=previous.id if previous is not None else uuid.uuid4(),
            project_id=project_id,
            source_id=source_id,
            figure_key=record.id,
            locator=record.locator,
            number=record.number,
            position=record.index,
            label=record.label,
            caption_original=record.caption,
            caption=previous.caption if previous is not None else None,
            context=record.context,
            description=record.description or (previous.description if same_image else ""),
            kind=kind,
            origin=record.origin,
            width=record.width,
            height=record.height,
            sha256=record.sha256,
            phash=record.phash,
            confidence=record.confidence,
            mined_excluded=record.excluded,
            mined_exclude_reason=record.exclude_reason or None,
            user_excluded=previous.user_excluded if previous is not None else None,
            bbox=record.bbox,
            storage_key=image_key,
            thumb_storage_key=thumb_key,
            source_sha256=mined.sha256,
            miner=MINER_VERSION,
            table_rows=record.table if record.table and kind == "table" else (previous.table_rows if keep_rows else []),  # type: ignore[union-attr]
            table_check=record.table_check if record.table and kind == "table" else (previous.table_check if keep_rows else ""),  # type: ignore[union-attr]
            created_at=previous.created_at if previous is not None else now,
            updated_at=now,
            deleted_at=None,
        ))
    rows.extend(
        replace(row, deleted_at=now, updated_at=now)
        for row in by_key.values()
        if row.deleted_at is None
    )
    return rows


def content_type_for(storage_key: str) -> str:
    guessed, _ = mimetypes.guess_type(PurePosixPath(storage_key).name)
    return guessed or "application/octet-stream"


class FigureService:
    def __init__(
        self,
        project_repository: ProjectRepository,
        source_repository: SourceRepository,
        figure_repository: SourceFigureRepository,
        storage: FileStorage,
    ) -> None:
        self._projects = project_repository
        self._sources = source_repository
        self._figures = figure_repository
        self._storage = storage

    async def _require_project(self, project_id: uuid.UUID) -> None:
        if await self._projects.get(project_id) is None:
            raise NotFound(f"project {project_id} does not exist")

    async def _require_source(self, project_id: uuid.UUID, source_id: uuid.UUID) -> None:
        await self._require_project(project_id)
        if await self._sources.get(project_id, source_id) is None:
            raise NotFound(f"source {source_id} does not exist")

    async def list_for_source(
        self, project_id: uuid.UUID, source_id: uuid.UUID
    ) -> list[SourceFigure]:
        await self._require_source(project_id, source_id)
        return await self._figures.list_for_source(project_id, source_id)

    async def update(
        self,
        project_id: uuid.UUID,
        source_id: uuid.UUID,
        figure_id: uuid.UUID,
        changes: dict[str, Any],
    ) -> SourceFigure:
        """`changes`: `caption` (a blank one or None restores the source's
        own) and/or `excluded`."""
        await self._require_source(project_id, source_id)
        if await self._figures.get(project_id, source_id, figure_id) is None:
            raise NotFound(f"figure {figure_id} does not exist")
        updates: dict[str, Any] = {}
        if "caption" in changes:
            updates["caption"] = (changes["caption"] or "").strip() or None
        if changes.get("excluded") is not None:
            updates["user_excluded"] = bool(changes["excluded"])
        return await self._figures.update_user_fields(
            figure_id, updates, datetime.now(timezone.utc)
        )

    async def search(
        self, project_id: uuid.UUID, query: str | None, *, limit: int, offset: int
    ) -> tuple[list[SourceFigure], int]:
        await self._require_project(project_id)
        return await self._figures.search(project_id, query, limit=limit, offset=offset)

    async def open_image(
        self, project_id: uuid.UUID, figure_key: str, size: ImageSize
    ) -> tuple[SourceFigure, str, AsyncIterator[bytes]]:
        """`(figure, content type, chunks)` of a figure's image or thumbnail."""
        await self._require_project(project_id)
        figure = await self._figures.get_by_key(project_id, figure_key)
        if figure is None:
            raise NotFound(f"figure {figure_key} does not exist")
        key = figure.thumb_storage_key if size == "thumb" else figure.storage_key
        return figure, content_type_for(key), await self._storage.open(key)


async def stage_figures(
    source_dir: Path,
    figures: Sequence[SourceFigure],
    *,
    own_work: bool,
    storage: FileStorage,
) -> None:
    """Write the engine's sidecar for one source staged at
    `source_dir/<file name>`: `.figures/figures.json` (every figure, excluded
    ones with their reason, user captions applied) plus the images of the
    kept ones. The engine trusts it only while its `sha256` matches the file;
    a source with no figures gets no sidecar. A run that reuses a work
    directory stages again over the sidecar there (issue #466): the new one
    is written beside it and replaces it only when it is complete, so figures
    of another miner version or images that cannot be fetched leave the
    sidecar as it was (the engine then keeps the figures it had, or mines the
    source itself) - an image already there under the same name (images are
    named by their hash) is copied, not fetched again."""
    directory = source_dir / SIDECAR_DIR
    if not figures:
        await asyncio.to_thread(shutil.rmtree, directory, True)
        return
    if any(figure.miner != MINER_VERSION for figure in figures):
        return
    fresh = source_dir / f"{SIDECAR_DIR}.new"
    await asyncio.to_thread(shutil.rmtree, fresh, True)
    try:
        await _write_sidecar(fresh, figures, own_work=own_work, storage=storage, reuse=directory)
    except Exception:  # noqa: BLE001 - a sidecar only saves the engine mining again
        logger.exception("figures of %s could not be staged; the sidecar there is kept", source_dir.name)
        await asyncio.to_thread(shutil.rmtree, fresh, True)
        return

    def swap() -> None:
        shutil.rmtree(directory, True)
        fresh.rename(directory)

    await asyncio.to_thread(swap)


async def _write_sidecar(
    directory: Path, figures: Sequence[SourceFigure], *, own_work: bool, storage: FileStorage,
    reuse: Path | None = None,
) -> None:
    await asyncio.to_thread(directory.mkdir, parents=True, exist_ok=True)
    records: list[FigureRecord] = []
    for figure in figures:
        asset = PurePosixPath(figure.storage_key).name
        records.append(FigureRecord(
            id=figure.figure_key,
            source_id="",  # the engine rebinds ids to the staged path
            rel_path="",
            locator=figure.locator,  # type: ignore[arg-type]
            number=figure.number,
            index=figure.position,
            asset=asset,
            width=figure.width,
            height=figure.height,
            sha256=figure.sha256,
            phash=figure.phash,
            origin=figure.origin,  # type: ignore[arg-type]
            bbox=figure.bbox,
            label=figure.label,
            caption=figure.effective_caption,
            context=figure.context,
            description=figure.description,
            kind=figure.kind,
            confidence=figure.confidence,
            excluded=figure.excluded,
            exclude_reason=figure.exclude_reason or "",
            table=figure.table_rows,
            table_check=figure.table_check,
        ))
        if not figure.excluded:
            staged = reuse / asset if reuse is not None else None
            if staged is not None and await asyncio.to_thread(staged.is_file):
                await asyncio.to_thread(shutil.copyfile, staged, directory / asset)
            else:
                await _download(storage, figure.storage_key, directory / asset)
    manifest = SourceFigures(
        source_id="", rel_path="", sha256=figures[0].source_sha256, figures=records,
        directory=directory, own_work=own_work,
    ).manifest()
    await asyncio.to_thread(atomic_write_json, directory / MANIFEST, manifest)


async def _download(storage: FileStorage, key: str, path: Path) -> None:
    handle = await asyncio.to_thread(path.open, "wb")
    try:
        async for chunk in await storage.open(key):
            await asyncio.to_thread(handle.write, chunk)
    finally:
        await asyncio.to_thread(handle.close)
