"""A project's citations rendered in a CSL style, for the web preview (issue #176).

The editor shows the stored, style-neutral markers (`[kb_<source_id>_page_3_1]`)
as the text the book will print. That text comes from the engine's own
renderer (`engine.assemble.citeproc.render_document`, pandoc's citeproc) run
over the whole outline in the engine's order, so numbered styles number by
first citation in the book and author-date styles disambiguate across it -
the browser runs no citeproc of its own and the preview equals the PDF.

The citation index is the latest run's `kb_sources.json` (chunk -> page, web
references), extended with the project's sources it does not know, whose
markers resolve from the key itself. Records are the sources' current ones.
A rendering is cached in-process by a digest of everything it depends on;
the digest is also the response's ETag.
"""

from __future__ import annotations

import hashlib
import json
import asyncio
import subprocess
import threading
import uuid
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Any, Generic, Hashable, TypeVar

from starlette.concurrency import run_in_threadpool

from api.core.errors import NotFound, ServiceUnavailable, ValidationFailed
from api.domain.models import BibStatus, File, OutlineNode, Project, Source
from api.domain.outline import build_tree, flatten
from api.domain.ports import OutlineRepository, ProjectRepository, RunRepository
from api.infrastructure.cli.book_command import OUT_DIRNAME, kb_source_id, staged_source_path
from engine.assemble.citations import CitationIndex, add_unindexed_sources, find_citations
from engine.assemble.figures import FigureRenderer
from engine.assemble.citeproc import (
    RENDERER_VERSION,
    BibliographyEntry,
    CiteItem,
    CiteprocError,
    Rendered,
    render_document,
)
from engine.assemble.latex import pandoc_available
from engine.assemble.records import SourceItems, record_entries
from engine.assemble.styles import CitationStyle, UnknownStyle, get_style
from engine.figures.kb import KB_FIGURES, RunFigures
from engine.spec.language import detect_language, normalize_language

K = TypeVar("K", bound=Hashable)
V = TypeVar("V")

# pandoc processes rendering previews at once; more requests wait their turn.
RENDER_CONCURRENCY = 2


class _Lru(Generic[K, V]):
    def __init__(self, size: int) -> None:
        self._size = size
        self._items: OrderedDict[K, V] = OrderedDict()
        self._lock = threading.Lock()

    def get(self, key: K) -> V | None:
        with self._lock:
            if key not in self._items:
                return None
            self._items.move_to_end(key)
            return self._items[key]

    def put(self, key: K, value: V) -> None:
        with self._lock:
            self._items[key] = value
            self._items.move_to_end(key)
            while len(self._items) > self._size:
                self._items.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            self._items.clear()


_renderings: _Lru[str, "CitationPreview"] = _Lru(64)
# Run files by (path, mtime_ns, size): `kb_sources.json` holds every chunk's excerpt.
_run_files: _Lru[tuple[str, int, int], dict[str, Any] | None] = _Lru(8)
_render_slots: asyncio.Semaphore | None = None  # created on first use, inside the event loop
_in_flight: dict[str, "asyncio.Future[CitationPreview]"] = {}
# The preview waits at most this long for pandoc (a run's assembly allows more).
PREVIEW_TIMEOUT_S = 20.0


@dataclass(frozen=True)
class PreviewSource:
    kb_source_id: str
    source_id: uuid.UUID
    status: BibStatus


@dataclass
class CitationPreview:
    style: CitationStyle
    language: str
    clusters: dict[str, Rendered] = field(default_factory=dict)
    bibliography: list[BibliographyEntry] = field(default_factory=list)
    unresolved: dict[str, list[str]] = field(default_factory=dict)
    sources: dict[str, PreviewSource] = field(default_factory=dict)  # by KB source id
    etag: str = ""


@dataclass
class PreparedPreview:
    """Everything a rendering depends on, resolved without pandoc."""

    style: CitationStyle
    language: str
    sections: list[tuple[str, str]]
    index: CitationIndex
    items: SourceItems
    resolved: dict[str, tuple[CiteItem, dict[str, Any]] | None]
    sources: dict[str, PreviewSource]
    digest: str

    def item_for(self, key: str) -> tuple[CiteItem, dict[str, Any]] | None:
        return self.resolved[key] if key in self.resolved else self.items(key)


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        stat = path.stat()
    except OSError:
        return None
    cache_key = (str(path), stat.st_mtime_ns, stat.st_size)
    cached = _run_files.get(cache_key)
    if cached is not None:
        return cached
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    data = data if isinstance(data, dict) else None
    _run_files.put(cache_key, data)
    return data


@lru_cache(maxsize=1)
def _pandoc_version() -> str:
    try:
        out = subprocess.run(["pandoc", "--version"], capture_output=True, text=True, timeout=10, check=False).stdout
    except (OSError, subprocess.SubprocessError):
        return ""
    return out.splitlines()[0] if out else ""


@lru_cache(maxsize=None)
def _file_digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _chapter_numbers(nodes: list[OutlineNode]) -> dict[str, int]:
    """Node id -> the 1-based position of its top-level ancestor (figure numbers are per chapter)."""
    by_id = {node.id: node for node in nodes}
    roots = [node.id for node in nodes if node.parent_id is None]
    out: dict[str, int] = {}
    for node in nodes:
        top = node
        while top.parent_id is not None and top.parent_id in by_id:
            top = by_id[top.parent_id]
        out[str(node.id)] = roots.index(top.id) + 1 if top.id in roots else 0
    return out


def _run_figures(out_dir: Path | None) -> RunFigures | None:
    if out_dir is None or not (out_dir / KB_FIGURES).is_file():
        return None
    try:
        return RunFigures.load(out_dir)
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _graph_language(out_dir: Path | None) -> str | None:
    if out_dir is None:
        return None
    graph = (_read_json(out_dir / "structure_graph.json") or {}).get("graph") or {}
    return normalize_language(str(graph.get("language") or "")) if isinstance(graph, dict) else None


def prepare_preview(
    project: Project,
    style_value: str | None,
    nodes: list[OutlineNode],
    sources: list[tuple[Source, File]],
    out_dir: Path | None,
    today: date,
) -> PreparedPreview:
    """Resolve every marker of `nodes` (outline order) to its source item and
    digest the result; no pandoc. The language is the project's, else the
    latest run's (`out_dir`), else the one the content is written in."""
    sections = [(str(node.id), node.content_markdown) for node in nodes if node.content_markdown.strip()]
    chapters = _chapter_numbers(nodes)
    language = (
        normalize_language(project.language or "")
        or _graph_language(out_dir)
        or detect_language("\n\n".join(text for _key, text in sections))
    )
    try:
        style = get_style(style_value, language)
    except UnknownStyle as exc:
        raise ValidationFailed(str(exc), code="unknown_citation_style") from None

    kb_data = _read_json(out_dir / "kb_sources.json") if out_dir is not None else None
    index = CitationIndex.from_kb_sources(kb_data)
    figures = _run_figures(out_dir)
    if figures is not None:
        # As the book's assembly does: figures are placed (and credited) before the citations
        # are rendered, so a credit takes its number in document order like in the PDF.
        # Credits cite through the source-marker seam; an image source has no text, so the
        # index may not know it yet.
        for sid, path in figures.credited_sources().items():
            if sid not in index.sources:
                index.add_source(sid, path)
        renderer = FigureRenderer(figures, language, mode="markdown", per_chapter=True)
        renderer.number_sections([(key, chapters.get(key, 0), text) for key, text in sections])
        sections = [(key, renderer.render(text, key)) for key, text in sections]
    project_sources: dict[str, PreviewSource] = {}
    paths: dict[str, str] = {}
    entries: dict[str, dict[str, Any]] = {}
    for source, file in sources:
        sid = kb_source_id(source.id, file.filename)
        project_sources[sid] = PreviewSource(sid, source.id, source.bib_status)
        paths[sid] = str(staged_source_path(source.id, file.filename))
        if source.citable_record is not None:
            entries[sid] = {"csl": source.citable_record, "bib_status": source.bib_status.value}
    add_unindexed_sources(index, paths, (text for _key, text in sections))
    # A project source cites its current record (the next run stages that
    # one) - by file name while it is only a suggestion, as the book does; a
    # source only the run knew keeps the record the run had.
    staged = record_entries(kb_data)
    items = SourceItems(index, {sid: e for sid, e in staged.items() if sid not in project_sources} | entries, today)

    resolved: dict[str, tuple[CiteItem, dict[str, Any]] | None] = {}
    for _key, text in sections:
        for match in find_citations(text, index):
            for key in match.keys:
                if key not in resolved:
                    resolved[key] = items(key)
    digest = hashlib.sha256(
        json.dumps(
            {
                "renderer": [RENDERER_VERSION, _pandoc_version()],
                "style": [style.id, _file_digest(style.path)],
                "language": language,
                "sections": sections,
                "resolved": {
                    key: None if found is None else [found[0].id, found[0].locator, found[1]]
                    for key, found in sorted(resolved.items())
                },
                "sources": sorted((sid, str(s.source_id), s.status.value) for sid, s in project_sources.items()),
            },
            ensure_ascii=False,
            sort_keys=True,
            default=str,
        ).encode("utf-8")
    ).hexdigest()
    return PreparedPreview(style, language, sections, index, items, resolved, project_sources, digest)


def render_preview(prepared: PreparedPreview) -> CitationPreview:
    """Render a prepared preview through the engine (one pandoc call; blocking)."""
    try:
        document = render_document(
            prepared.sections, prepared.index, prepared.item_for, prepared.style, prepared.language,
            timeout=PREVIEW_TIMEOUT_S,
        )
    except CiteprocError as exc:
        raise ServiceUnavailable(f"citations could not be rendered: {exc}", code="citeproc_failed") from None
    return CitationPreview(
        style=prepared.style,
        language=prepared.language,
        clusters=document.clusters,
        bibliography=document.bibliography,
        unresolved=document.unresolved,
        sources=prepared.sources,
        etag=prepared.digest,
    )


class CitationPreviewService:
    def __init__(
        self,
        projects: ProjectRepository,
        outline: OutlineRepository,
        runs: RunRepository,
    ) -> None:
        self._projects = projects
        self._outline = outline
        self._runs = runs

    async def render(
        self,
        project_id: uuid.UUID,
        sources: list[tuple[Source, File]],
        *,
        style: str | None = None,
        if_none_match: str | None = None,
    ) -> CitationPreview | str:
        """The project's citations in `style` (default: the project's), or
        just the ETag (a `str`) when it is the one `if_none_match` names."""
        project = await self._projects.get(project_id)
        if project is None:
            raise NotFound(f"project {project_id} does not exist")
        nodes = flatten(build_tree(await self._outline.list(project_id)))
        run = await self._runs.get(project.last_run_id) if project.last_run_id else None
        out_dir = Path(run.work_dir) / OUT_DIRNAME if run is not None else None
        prepared = await run_in_threadpool(
            prepare_preview, project, style or project.citation_style, nodes, sources, out_dir, date.today()
        )
        if if_none_match is not None and _etag_values(if_none_match) & {prepared.digest, "*"}:
            return prepared.digest
        cached = _renderings.get(prepared.digest)
        if cached is not None:
            return cached
        if not pandoc_available():
            raise ServiceUnavailable("pandoc is not installed on this server", code="pandoc_missing")
        return await _render_once(prepared)


async def _render_once(prepared: PreparedPreview) -> CitationPreview:
    """One render per digest at a time (identical concurrent requests share
    it), at most `RENDER_CONCURRENCY` pandoc processes; waiting requests hold
    no worker thread."""
    global _render_slots
    pending = _in_flight.get(prepared.digest)
    if pending is not None:
        return await asyncio.shield(pending)
    future: asyncio.Future[CitationPreview] = asyncio.get_running_loop().create_future()
    _in_flight[prepared.digest] = future
    try:
        if _render_slots is None:
            _render_slots = asyncio.Semaphore(RENDER_CONCURRENCY)
        async with _render_slots:
            preview = await run_in_threadpool(render_preview, prepared)
        _renderings.put(prepared.digest, preview)
        future.set_result(preview)
        return preview
    except BaseException as exc:
        future.set_exception(exc)
        future.exception()  # retrieved: no "never retrieved" warning when nobody else waited
        raise
    finally:
        _in_flight.pop(prepared.digest, None)


def _etag_values(header: str) -> set[str]:
    """The entity tags an `If-None-Match` header lists, quotes and `W/` removed."""
    values = set()
    for part in header.split(","):
        part = part.strip().removeprefix("W/").strip('"')
        if part:
            values.add(part)
    return values


def clear_cache() -> None:
    """For tests: forget every rendering and run file read."""
    _renderings.clear()
    _run_files.clear()
