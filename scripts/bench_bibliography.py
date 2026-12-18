"""Bibliographic-record resolver benchmark on a directory of real documents.

Usage (from the repo root):

    # every PDF/DOCX/PPTX under the given directories, lookups + LLM
    python scripts/bench_bibliography.py ~/papers ~/slides --out /tmp/bib-eval

    # identifiers and Crossref title search only (no LLM, no OpenAlex)
    python scripts/bench_bibliography.py ~/papers --out /tmp/bib-eval --no-llm --no-openalex

    # per-kind numbers: a CSV with columns `file,kind` (file name or relative path)
    python scripts/bench_bibliography.py ~/papers --out /tmp/bib-eval --labels kinds.csv

Files are de-duplicated by content hash and resolved one at a time (the HTTP
client paces each host; the cache under `AUTOGENBOOK_BIB_CACHE_DIR` makes a
second run free). The LLM step uses the mini model of `AUTOGENBOOK_LLM_*`.
Writes `results.jsonl`, `results.csv` and `summary.md` to `--out`, which
should be outside the repository: the records describe the documents.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import dataclasses
import hashlib
import json
import os
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from engine.bibliography.resolve import Resolver  # noqa: E402
from engine.config import bib_settings_from_env, llm_settings_from_env  # noqa: E402
from engine.events import MemorySink  # noqa: E402
from engine.llm.client import LLMClient  # noqa: E402
from engine.llm.usage import UsageLedger  # noqa: E402
from engine.retrieval.ids import source_id_from_path  # noqa: E402

EXTS = {".pdf", ".docx", ".pptx"}
STEPS = ("doi", "arxiv", "isbn", "crossref-search", "openalex-search", "llm", None)


def collect(dirs: list[Path]) -> list[Path]:
    seen: set[str] = set()
    files: list[Path] = []
    for root in dirs:
        for path in sorted(root.rglob("*")):
            if path.is_file() and path.suffix.lower() in EXTS and not path.name.startswith("."):
                digest = hashlib.sha256(path.read_bytes()).hexdigest()
                if digest not in seen:
                    seen.add(digest)
                    files.append(path)
    return files


def load_labels(path: Path | None) -> dict[str, str]:
    if path is None:
        return {}
    with path.open(encoding="utf-8") as handle:
        return {row["file"]: row["kind"] for row in csv.DictReader(handle)}


def _row(path: Path, kind: str, result: dict[str, Any], seconds: float) -> dict[str, Any]:
    record = result.get("record") or {}
    names = record.get("author") or record.get("editor") or []
    first = (names[0].get("family") or names[0].get("literal") or "") if names else ""
    issued = ((record.get("issued") or {}).get("date-parts") or [[None]])[0][0]
    return {
        "file": path.name, "kind": kind, "status": result["status"], "source": result.get("source") or "",
        "type": record.get("type", ""), "title": record.get("title", ""), "first_author": first, "year": issued or "",
        "doi": record.get("DOI", ""), "isbn": record.get("ISBN", ""), "container": record.get("container-title", ""),
        "found_doi": ";".join(result["identifiers"].get("doi", [])), "found_isbn": ";".join(result["identifiers"].get("isbn", [])),
        "found_arxiv": ";".join(result["identifiers"].get("arxiv", [])), "notes": " | ".join(result.get("notes") or []),
        "errors": " | ".join(result.get("lookup_errors") or []), "seconds": round(seconds, 2),
    }


def summarize(rows: list[dict[str, Any]], stats: dict[str, Any]) -> str:
    total = len(rows)
    lines = ["# Bibliographic resolver benchmark", "", f"Documents: {total} (unique by content)", ""]
    lines += ["## Resolved by step", "", "| step | documents | share |", "|---|---|---|"]
    by_source = Counter(r["source"] or "missing" for r in rows)
    for step in [s or "missing" for s in STEPS]:
        if by_source.get(step):
            lines.append(f"| {step} | {by_source[step]} | {by_source[step] / total:.0%} |")
    lines += ["", "## Status", "", "| status | documents |", "|---|---|"]
    for status, count in Counter(r["status"] for r in rows).most_common():
        lines.append(f"| {status} | {count} |")
    kinds: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        kinds[row["kind"] or "unlabelled"].append(row)
    if len(kinds) > 1 or "unlabelled" not in kinds:
        lines += ["", "## By kind", "", "| kind | n | verified | suggested | missing | resolved by |", "|---|---|---|---|---|---|"]
        for kind, members in sorted(kinds.items()):
            status = Counter(r["status"] for r in members)
            sources = ", ".join(f"{s}:{n}" for s, n in Counter(r["source"] or "missing" for r in members).most_common())
            lines.append(f"| {kind} | {len(members)} | {status['verified']} | {status['suggested']} | {status['missing']} | {sources} |")
    lines += ["", "## Effort", "", f"- network requests: {stats['requests']}, HTTP cache hits: {stats['cache_hits']}",
              f"- wall time: {stats['seconds']:.0f} s, LLM calls: {stats['llm_calls']}"]
    return "\n".join(lines) + "\n"


async def run(args: argparse.Namespace) -> int:
    env = dict(os.environ)
    settings = bib_settings_from_env(env, lookup=not args.no_bib_lookup)
    if args.no_openalex:
        settings = dataclasses.replace(settings, openalex=False)
    llm = None
    if not args.no_llm:
        llm_settings = llm_settings_from_env(env)
        llm = LLMClient(llm_settings, ledger=UsageLedger(args.out / "llm_usage.jsonl"), sink=MemorySink(), concurrency=1)
    labels = load_labels(args.labels)
    files = collect(args.dirs)
    args.out.mkdir(parents=True, exist_ok=True)
    rows: list[dict[str, Any]] = []
    started = time.perf_counter()
    async with Resolver(settings, llm=llm) as resolver:
        with (args.out / "results.jsonl").open("w", encoding="utf-8") as jsonl:
            for index, path in enumerate(files, start=1):
                t0 = time.perf_counter()
                try:
                    result = (await resolver.resolve_file(path, id=source_id_from_path(Path(path.name)))).to_json()
                except Exception as exc:  # noqa: BLE001 - one unreadable file must not end the benchmark
                    result = {"record": None, "status": "missing", "source": None, "identifiers": {}, "notes": [],
                              "lookup_errors": [f"{type(exc).__name__}: {exc}"]}
                kind = labels.get(path.name) or labels.get(str(path)) or ""
                row = _row(path, kind, result, time.perf_counter() - t0)
                rows.append(row)
                jsonl.write(json.dumps({"path": str(path), **result}, ensure_ascii=False) + "\n")
                print(f"[{index}/{len(files)}] {row['status']:9} {row['source'] or '-':16} {path.name[:70]}", flush=True)
        stats = {"requests": resolver.http.requests, "cache_hits": resolver.http.cache_hits,
                 "seconds": time.perf_counter() - started, "llm_calls": len(llm.ledger.entries) if llm else 0}
    if llm is not None:
        await llm.aclose()
    with (args.out / "results.csv").open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0].keys()) if rows else ["file"])
        writer.writeheader()
        writer.writerows(rows)
    summary = summarize(rows, stats)
    (args.out / "summary.md").write_text(summary, encoding="utf-8")
    print(summary)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("dirs", nargs="+", type=Path, help="directories with source documents (searched recursively)")
    parser.add_argument("--out", type=Path, required=True, help="report directory (keep it outside the repository)")
    parser.add_argument("--labels", type=Path, default=None, help="CSV with columns file,kind for per-kind numbers")
    parser.add_argument("--no-llm", action="store_true", help="skip the LLM extraction step")
    parser.add_argument("--no-bib-lookup", action="store_true", help="no outbound lookups")
    parser.add_argument("--no-openalex", action="store_true", help="no OpenAlex title search (env AUTOGENBOOK_BIB_OPENALEX=0)")
    return asyncio.run(run(parser.parse_args(argv)))


if __name__ == "__main__":
    raise SystemExit(main())
