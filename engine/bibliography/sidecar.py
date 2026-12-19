"""The bibliographic-record sidecar next to a KB file.

A KB directory that holds exactly one source file may carry its record in
`record.csl.json` beside it (the API's run staging writes one per source,
`kb/<source uuid>/<file name>` + `kb/<source uuid>/record.csl.json`; a CLI
user can write one with `python -m engine resolve-source <file> --out
<dir>/record.csl.json`). The file is a `ResolveResult` in JSON: the CSL-JSON
item under `record` and its `status` (`verified|suggested|manual`); other keys
are ignored. The KB never indexes it (`engine.retrieval.extract.list_kb_files`)
and `kb_sources.json` attaches it to its source
(`KnowledgeBase.sources_json`: `sources[<source_id>].csl` / `.bib_status`).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

from engine.bibliography.csl import clean_text, normalize_item
from engine.util.fs import atomic_write_json

SIDECAR_NAME = "record.csl.json"
SIDECAR_STATUSES = frozenset({"verified", "suggested", "manual"})
MAX_SIDECAR_BYTES = 256 << 10


@dataclass(frozen=True)
class Sidecar:
    csl: dict[str, Any]
    status: str | None


def write_sidecar(directory: Path, record: Mapping[str, Any], status: str, source: str | None) -> Path:
    """Write `record` (a CSL-JSON item) with its status as the sidecar of the
    one KB file in `directory`."""
    if status not in SIDECAR_STATUSES:
        raise ValueError(f"a sidecar carries a record: status {status!r} is not one of {sorted(SIDECAR_STATUSES)}")
    path = directory / SIDECAR_NAME
    atomic_write_json(path, {"record": dict(record), "status": status, "source": source})
    return path


def read_sidecar(path: Path, *, id: str) -> Sidecar | None:
    """The sidecar at `path` with its record normalised and its CSL `id` set
    to `id` (the KB `source_id`), or None when it is absent, unreadable, too
    large or carries no record with a title."""
    try:
        if not path.is_file() or path.stat().st_size > MAX_SIDECAR_BYTES:
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, Mapping) or not isinstance(data.get("record"), Mapping):
        return None
    record = normalize_item(data["record"], id=id)
    if not clean_text(record.get("title")):
        return None
    status = data.get("status")
    return Sidecar(record, status if status in SIDECAR_STATUSES else None)


def refresh_records(data: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """`kb_sources.json` data with every source's record (`csl`,
    `bib_status`) read again from its sidecar: the index is built once, but
    the API rewrites the sidecars before every run and export, so a record the
    user confirmed or edited since applies without rebuilding the KB. An
    entry whose file is not alone in its directory, or no longer on disk,
    keeps what it had; one whose sidecar is gone loses its record."""
    if not isinstance(data, Mapping) or not isinstance(data.get("sources"), Mapping):
        return None if data is None else dict(data)
    sources: dict[str, Any] = dict(data["sources"])
    per_dir: dict[Path, int] = {}
    for entry in sources.values():
        if isinstance(entry, Mapping) and entry.get("source_path"):
            parent = Path(str(entry["source_path"])).parent
            per_dir[parent] = per_dir.get(parent, 0) + 1
    for sid, entry in sources.items():
        if not isinstance(entry, Mapping) or not entry.get("source_path"):
            continue
        path = Path(str(entry["source_path"]))
        if per_dir.get(path.parent) != 1 or not path.is_file():
            continue
        fresh = {k: v for k, v in entry.items() if k not in ("csl", "bib_status")}
        sidecar = read_sidecar(path.parent / SIDECAR_NAME, id=sid)
        if sidecar is not None:
            fresh["csl"] = sidecar.csl
            if sidecar.status is not None:
                fresh["bib_status"] = sidecar.status
        sources[sid] = fresh
    return {**data, "sources": sources}
