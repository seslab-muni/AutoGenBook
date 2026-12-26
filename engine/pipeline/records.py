"""Bibliographic records for the cited sources a run has none for.

API runs stage every record next to its file (`record.csl.json`, read into
`kb_sources.json:sources[<source_id>].csl`) and pass `--no-bib-lookup`. A run
of the bare CLI resolves the KB sources its sections cite with the same
resolver the API uses at upload (`engine.bibliography`), once per file
content: results are cached in `bib_records.json` keyed by source id and the
file's sha256, so a resumed run or an export never looks anything up again.
Each record keeps its status: a `suggested` one is cited by file name until
the user confirms it (`engine.assemble.records.SourceItems`), e.g. by writing
it as the source's sidecar with status `manual`.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, Iterable, Mapping

from engine.assemble.citations import CitationIndex, cited_keys
from engine.bibliography import Resolver, ResolveResult
from engine.bibliography.resolve import RESOLVER_VERSION
from engine.events import EventSink
from engine.retrieval.extract import Extractor
from engine.util.fs import atomic_write_json, read_json, sha256_file

CACHE_NAME = "bib_records.json"
_CONCURRENCY = 2


def cited_sources_without_record(
    texts: Iterable[str], index: CitationIndex, kb_data: Mapping[str, Any] | None
) -> dict[str, str]:
    """KB source id -> file path, for every cited source with no staged record."""
    staged = {sid for sid, entry in ((kb_data or {}).get("sources") or {}).items() if isinstance(entry, Mapping) and entry.get("csl")}
    out: dict[str, str] = {}
    for text in texts:
        for key in cited_keys(text, index):
            ref = index.lookup(key)
            if ref is not None and ref.kind == "kb" and ref.source_id and ref.source_path and ref.source_id not in staged:
                out.setdefault(ref.source_id, ref.source_path)
    return out


def _entry(result: Mapping[str, Any]) -> dict[str, Any]:
    return {"csl": result["record"], "bib_status": result.get("status")}


async def resolve_records(
    sources: Mapping[str, str], *, out_dir: Path, resolver_factory, sink: EventSink, scans: Extractor | None = None
) -> dict[str, dict[str, Any]]:
    """Record entries for `sources` (id -> path), shaped like
    `kb_sources.json`'s (`{"csl": item, "bib_status": status}`): cached ones,
    plus newly resolved ones when `resolver_factory` is given (None: lookups
    are off). `scans`: the extractor that OCRs scanned pages (the KB's
    options and cache, so pages the KB build OCR'd are not read again)."""
    cache_path = out_dir / CACHE_NAME
    cache: dict[str, dict[str, Any]] = read_json(cache_path) or {}
    records: dict[str, dict[str, Any]] = {}
    todo: list[tuple[str, Path, str]] = []
    for sid, raw in sources.items():
        path = Path(raw)
        try:
            sha = await asyncio.to_thread(sha256_file, path)
        except OSError:
            continue
        hit = cache.get(sid)
        if hit and hit.get("sha256") == sha and hit.get("resolver") == RESOLVER_VERSION:
            if hit.get("record"):
                records[sid] = _entry(hit)
            continue
        todo.append((sid, path, sha))
    if not todo or resolver_factory is None:
        return records
    gate = asyncio.Semaphore(_CONCURRENCY)
    async with resolver_factory() as resolver:

        async def one(sid: str, path: Path, sha: str) -> None:
            async with gate:
                result: ResolveResult = await resolver.resolve_file(path, id=sid, scans=scans)
            if result.record is not None or not result.lookup_errors:
                cache[sid] = {"sha256": sha, "resolver": RESOLVER_VERSION, **result.to_json()}  # a transient failure is retried next run
            if result.record is not None:
                records[sid] = _entry(result.to_json())

        results = await asyncio.gather(*(one(*item) for item in todo), return_exceptions=True)
    for (sid, path, _sha), result in zip(todo, results):
        if isinstance(result, asyncio.CancelledError):
            raise result
        if isinstance(result, BaseException):
            sink.emit("references", f"No bibliographic record for {path.name}: {str(result)[:200]}", level="warning")
    atomic_write_json(cache_path, cache)
    found = sum(1 for sid, _p, _s in todo if sid in records)
    sink.emit("references", f"Bibliographic records: {found} of {len(todo)} cited source(s) resolved")
    return records


def resolver_factory(settings, llm):  # noqa: ANN001, ANN201 - BibSettings, LLMClient
    """A `Resolver` factory, or None when lookups are disabled (`--no-bib-lookup`)."""
    if not settings.lookup:
        return None
    return lambda: Resolver(settings, llm=llm)
