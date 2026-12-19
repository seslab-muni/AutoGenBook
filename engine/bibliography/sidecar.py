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
