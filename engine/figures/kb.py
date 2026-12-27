"""The figures of a run's knowledge base: mined (or taken from the API's
staging), described when a vision model is configured, credited, and written
to `kb_figures.json` (contract below).

Sources: every PDF/PPTX/DOCX/image file under the KB directory. A source the
API has already mined comes with a sidecar, `<file's directory>/.figures/`
(`figures.json` plus the images, with the user's exclusions, caption edits and
the source's own-work flag applied); the engine trusts it when its sha256
matches the file. Anything else is mined here, into `out/.kb_cache/figures/`
(cached across runs by content in the extraction cache).

`kb_figures.json` (version 1)::

    {"version": 1,
     "figures": [{...FigureRecord, "asset_path": "<image, relative to out/>",
                  "source_path": "<source file, relative to out/>",
                  "credit": true}]}

Paths are relative to `out/` (the run's work directory holds both the KB and
`out/`), so the file names no server paths and is only valid in its run.

`credit` is false for figures of a source the user marked as their own work.
`sources` (optional; files written before it have none) lists every source
file the figures were collected from, relative to `out/`, including those
without figures: `refresh_figures` mines only the others.

A run that does not collect the figures itself (an export, a text-alternative
draft) brings them up to date with the KB directory first (`refresh_figures`):
the web app stages every source's sidecar again before such a run, and a
source attached since the last full run in full.
"""

from __future__ import annotations

import asyncio
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from engine.figures.mine import MANIFEST, MineOptions, SourceFigures, mine_source, supported
from engine.figures.types import FigureRecord, make_credit_key
from engine.retrieval.ids import source_id_from_path
from engine.util.fs import atomic_write_json, read_json, sha256_file

KB_FIGURES = "kb_figures.json"
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg"}
SIDECAR_DIR = ".figures"
VERSION = 1


@dataclass
class RunFigure:
    record: FigureRecord
    asset_path: Path
    source_path: Path
    credit: bool = True

    @property
    def id(self) -> str:
        return self.record.id

    @property
    def offerable(self) -> bool:
        """The writer is only offered figures it can know something about. A
        table is offered too: rebuilt as a table when its cells were confirmed
        (`engine.figures.tables`), else as its picture."""
        r = self.record
        return not r.excluded and bool(r.caption or r.description or r.context or r.table) and r.kind not in ("decorative", "equation")

    @property
    def is_table(self) -> bool:
        """Printed as a rebuilt table (rows confirmed), not as a picture."""
        return self.record.kind == "table" and bool(self.record.table)

    def to_json(self, out_dir: Path) -> dict[str, Any]:
        return {
            **self.record.to_json(), "asset_path": os.path.relpath(self.asset_path, out_dir),
            "source_path": os.path.relpath(self.source_path, out_dir), "credit": self.credit,
        }

    @classmethod
    def from_json(cls, data: dict[str, Any], out_dir: Path) -> "RunFigure":
        return cls(
            record=FigureRecord.from_json(data), asset_path=(out_dir / str(data.get("asset_path") or "")).resolve(),
            source_path=(out_dir / str(data.get("source_path") or "")).resolve(), credit=bool(data.get("credit", True)),
        )


@dataclass
class RunFigures:
    figures: dict[str, RunFigure] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    # Every source file (resolved) the figures were collected from, with or without figures.
    sources: set[Path] = field(default_factory=set)

    def get(self, figure_id: str) -> RunFigure | None:
        return self.figures.get(figure_id)

    def offerable(self) -> list[RunFigure]:
        return [f for f in self.figures.values() if f.offerable]

    def dump(self, out_dir: Path) -> None:
        atomic_write_json(out_dir / KB_FIGURES, {
            "version": VERSION, "figures": [f.to_json(out_dir) for f in self.figures.values()],
            "sources": sorted(os.path.relpath(p, out_dir) for p in self.sources),
        })

    @classmethod
    def load(cls, out_dir: Path) -> "RunFigures":
        data = read_json(out_dir / KB_FIGURES) or {}
        if data.get("version") != VERSION:
            return cls()
        work_dir = out_dir.resolve().parent
        figures = [RunFigure.from_json(f, out_dir) for f in data.get("figures") or []]
        for figure in figures:
            # Files written before credits went through the source-marker seam stored chunk keys.
            record = figure.record
            record.credit_key = make_credit_key(record.source_id, record.locator, record.number)
        listed = data.get("sources")
        sources = (
            {(out_dir / str(p)).resolve() for p in listed} if isinstance(listed, list)
            else {f.source_path for f in figures}  # written before the list: the sources with figures
        )
        # Only images inside the run's work directory, and only images, are ever copied out.
        kept = {f.id: f for f in figures if f.asset_path.is_relative_to(work_dir) and f.asset_path.suffix.lower() in IMAGE_SUFFIXES}
        return cls(kept, sources=sources)

    def credited_sources(self) -> dict[str, str]:
        """KB source id -> path of every source a figure credit cites. The
        text index lists every text source already; an image source (no
        text, no chunks) must be added so its source marker resolves."""
        return {f.record.source_id: str(f.source_path) for f in self.figures.values() if f.credit}


def figure_sources(kb_dir: Path) -> list[Path]:
    """Files the miner reads, outside hidden directories (sidecars, caches)."""
    return sorted(
        p for p in kb_dir.rglob("*")
        if p.is_file() and supported(p) and not any(part.startswith(".") for part in p.relative_to(kb_dir).parts)
    )


def _sidecar(path: Path, kb_dir: Path) -> SourceFigures | None:
    directory = path.parent / SIDECAR_DIR
    staged = SourceFigures.load(directory) if (directory / MANIFEST).is_file() else None
    if staged is None or staged.sha256 != sha256_file(path):
        return None
    rel_path = path.relative_to(kb_dir).as_posix()
    source_id = source_id_from_path(path, kb_dir)
    for record in staged.figures:
        record.rebind(source_id, rel_path)
    staged.source_id, staged.rel_path = source_id, rel_path
    return staged


async def collect_figures(
    kb_dir: Path,
    out_dir: Path,
    *,
    options: MineOptions,
    describe: "Callable[..., Any] | None" = None,
    log: Callable[[str], None] = lambda _m: None,
    warn: Callable[[str], None] = lambda _m: None,
) -> RunFigures:
    """Mine or load every source's figures, describe them (`describe`, an
    async callable, when given), assign credit keys and write `kb_figures.json`."""
    kb_dir = kb_dir.expanduser().resolve()
    run = RunFigures()
    for path in figure_sources(kb_dir):
        try:
            source = _sidecar(path, kb_dir)
            staged = source is not None
            if source is None:
                target = out_dir / ".kb_cache" / "figures" / source_id_from_path(path, kb_dir)
                source = await asyncio.to_thread(mine_source, path, kb_dir, target, options)
            if describe is not None and any(
                not r.excluded and ((not r.description and not r.caption) or (r.kind == "table" and not r.table)) for r in source.figures
            ):
                # At run time only figures without a caption are described: they
                # cannot be offered otherwise, and drafting waits for this task.
                # The API describes every figure at upload time. Table pictures not
                # rebuilt yet are tried (results are cached by image).
                await describe(source, persist=not staged, uncaptioned_only=True)  # the API's staging is not ours to rewrite
        except Exception as exc:  # noqa: BLE001 - one unreadable file must not cost the run its figures
            message = f"{path.name}: figures not mined ({type(exc).__name__}: {str(exc)[:200]})"
            run.warnings.append(message)
            warn(message)
            continue
        for message in source.warnings:
            warn(f"{path.name}: {message}")
        _add_source(run, source, path)
    run.dump(out_dir)
    kept = sum(1 for f in run.figures.values() if not f.record.excluded)
    log(f"Figures: {len(run.figures)} found in {len({f.source_path for f in run.figures.values()})} source(s), {kept} usable")
    return run


def _add_source(run: RunFigures, source: SourceFigures, path: Path) -> None:
    for record in source.figures:
        record.credit_key = make_credit_key(source.source_id, record.locator, record.number)
        run.figures[record.id] = RunFigure(record, (source.directory / record.asset).resolve(), path.resolve(), credit=not source.own_work)
    run.sources.add(path.resolve())


async def refresh_figures(
    kb_dir: Path,
    out_dir: Path,
    *,
    options: MineOptions,
    log: Callable[[str], None] = lambda _m: None,
    warn: Callable[[str], None] = lambda _m: None,
) -> RunFigures:
    """The run's figures (`kb_figures.json`) brought up to date with the KB
    directory, for a run that does not collect them (an export, a text-
    alternative draft): a source with a sidecar matching its file gets the
    sidecar's figures (the web app stages them again before such a run, with
    the exclusions and captions as they are now), keeping a description the
    collecting run gave a figure the sidecar has none for; a source the
    figures were never collected from (attached since the last full run, with
    no sidecar) is mined. Nothing is described: no model is asked. Everything
    else stays as the collecting run left it - unless pictures it points at
    are gone, when the source is mined again. Writes the file only when
    something changed."""
    kb_dir = kb_dir.expanduser().resolve()
    run = RunFigures.load(out_dir) if (out_dir / KB_FIGURES).is_file() else RunFigures()
    before = {f.id: f.to_json(out_dir) for f in run.figures.values()}, set(run.sources)
    added: set[Path] = set()
    for path in figure_sources(kb_dir):
        resolved = path.resolve()
        try:
            source = _sidecar(path, kb_dir)
            if source is None:
                known = [f for f in run.figures.values() if f.source_path == resolved]
                if resolved in run.sources and all(f.asset_path.is_file() for f in known if not f.record.excluded):
                    continue  # as collected, pictures and all
                target = out_dir / ".kb_cache" / "figures" / source_id_from_path(path, kb_dir)
                source = await asyncio.to_thread(mine_source, path, kb_dir, target, options)
        except Exception as exc:  # noqa: BLE001 - one unreadable file must not cost the run its figures
            message = f"{path.name}: figures not mined ({type(exc).__name__}: {str(exc)[:200]})"
            run.warnings.append(message)
            warn(message)
            continue
        if resolved not in run.sources:
            added.add(resolved)
        previous = {fid: f for fid, f in run.figures.items() if f.source_path == resolved}
        for fid in previous:
            del run.figures[fid]
        for record in source.figures:
            old = previous.get(record.id)
            if old is not None and not record.description and old.record.sha256 == record.sha256:
                record.description = old.record.description
        _add_source(run, source, path)
    after = {f.id: f.to_json(out_dir) for f in run.figures.values()}, run.sources
    if after != before:
        run.dump(out_dir)
    if added:
        count = sum(1 for f in run.figures.values() if f.source_path in added and not f.record.excluded)
        log(f"Figures: {count} usable added from {len(added)} source(s) the last full run did not have")
    return run
