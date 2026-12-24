"""Engine-private resumable state under `out/.engine/`.

- `WorkStore`: the result of each finished stage of a leaf chain
  (`<key>.<stage>.json`, tagged with a fingerprint of the node's brief), so an
  interrupted run resumes after the last finished stage. Cleared when the
  section file is written, so a later regenerate starts from scratch.
- `VersionLog`: each leaf's draft and revision rounds, for evaluating the
  review loop.
- `SectionMeta`: per-leaf summary/key terms/citations for the consistency pass.
"""

from __future__ import annotations

import hashlib
import json
import threading
from pathlib import Path
from typing import Any

from engine.util.fs import atomic_write_json, read_json


def fingerprint(*parts: Any) -> str:
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")).hexdigest()[:24]


class WorkStore:
    def __init__(self, root: Path) -> None:
        self.root = root

    def _path(self, key: str, stage: str) -> Path:
        return self.root / "work" / f"{key}.{stage}.json"

    def save(self, key: str, stage: str, fp: str, data: dict[str, Any]) -> None:
        atomic_write_json(self._path(key, stage), {"fingerprint": fp, "data": data})

    def load(self, key: str, stage: str, fp: str) -> dict[str, Any] | None:
        payload = read_json(self._path(key, stage))
        if not isinstance(payload, dict) or payload.get("fingerprint") != fp or not isinstance(payload.get("data"), dict):
            return None
        return payload["data"]

    def last_stage(self, key: str, fp: str, stages: tuple[str, ...]) -> str | None:
        last = None
        for stage in stages:
            if self.load(key, stage, fp) is None:
                break
            last = stage
        return last

    def clear(self, key: str) -> None:
        folder = self.root / "work"
        if not folder.is_dir():
            return
        for path in folder.glob(f"{key}.*.json"):
            # `1-1.draft.json` must not match leaf `1-10`: the glob is exact on the key.
            if path.name.split(".", 1)[0] == key:
                try:
                    path.unlink()
                except OSError:
                    pass


class VersionLog:
    """Each leaf's texts as the review loop produced them, kept for evaluating
    the loop (`scripts/bench_review.py`); the engine never reads them back.

    `versions/<key>.json` holds `fingerprint` (the leaf's `WorkStore`
    fingerprint), `draft` (the draft stage's work data, so a benchmark can
    replay the loop from the same draft) and `texts`: label (`draft`,
    `round1`, `round2`, ...) -> `{body, review, context, operations, kept}`: the
    review of that text, the excerpts its author had and, for a round, the
    report of the targeted revision that made it and whether the loop kept it
    (false: undone, the next round revised the text before it; issue #319). A full run starts the log afresh; a
    leaf's draft resets its own, a (resumed) revise pass drops the rounds it
    redoes. Writing is best-effort: a failed write never changes the run."""

    def __init__(self, root: Path) -> None:
        self.root = root / "versions"
        self._lock = threading.Lock()

    def path(self, key: str) -> Path:
        return self.root / f"{key}.json"

    def start(self, key: str, fp: str, draft: dict[str, Any]) -> None:
        texts = {"draft": {"body": draft.get("body", ""), "context": draft.get("context", "")}}
        self._write(key, {"fingerprint": fp, "draft": draft, "texts": texts})

    def record(
        self, key: str, label: str, *, body: str | None = None, review: dict[str, Any] | None = None, context: str | None = None,
        operations: dict[str, Any] | None = None, kept: bool | None = None,
    ) -> None:
        """Set `label`'s text, review, excerpts, the report of the targeted
        revision that made it and/or whether the loop kept it (`kept` false:
        undone, issue #319). A log without a draft - e.g. a resume from a run
        that kept none - is not written."""
        with self._lock:
            data = self._read(key)
            if data is None:
                return
            entry = data["texts"].setdefault(label, {})
            for name, value in (("body", body), ("review", review), ("context", context), ("operations", operations), ("kept", kept)):
                if value is not None:
                    entry[name] = value
            self._write_locked(key, data)

    def drop_rounds(self, key: str, *, after: int) -> None:
        """Forget the revision rounds after `after`: a resumed revise pass
        redoes them, and a round it does not reach must not stay logged."""
        with self._lock:
            data = self._read(key)
            if data is None:
                return
            stale = [label for label in data["texts"] if label.startswith("round") and int(label[5:] or 0) > after]
            if stale:
                for label in stale:
                    del data["texts"][label]
                self._write_locked(key, data)

    def _read(self, key: str) -> dict[str, Any] | None:
        data = read_json(self.path(key))
        return data if isinstance(data, dict) and isinstance(data.get("texts"), dict) else None

    def _write(self, key: str, data: dict[str, Any]) -> None:
        with self._lock:
            self._write_locked(key, data)

    def _write_locked(self, key: str, data: dict[str, Any]) -> None:
        try:
            atomic_write_json(self.path(key), data)
        except OSError:
            pass  # a benchmark aid: never a reason for a pass to fail


class SectionMeta:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()
        data = read_json(path)
        self.data: dict[str, dict[str, Any]] = data if isinstance(data, dict) else {}

    def get(self, key: str) -> dict[str, Any] | None:
        return self.data.get(key)

    def set(self, key: str, value: dict[str, Any]) -> None:
        with self._lock:
            self.data[key] = value
            atomic_write_json(self.path, self.data)

    def reset(self) -> None:
        with self._lock:
            self.data = {}
            if self.path.exists():
                self.path.unlink()
