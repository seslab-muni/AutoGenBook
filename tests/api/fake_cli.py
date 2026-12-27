"""Argparse-compatible stand-in for `main.py` (book mode), for tests only.

`subprocess_runner.py` and `book_command.py` are meant to be testable
without an LLM key. Pointing `Settings.cli_entrypoint` at this file (see the
`CLI_ENTRYPOINT` setting) makes `subprocess_runner.run()` drive this script
instead of the real CLI.

This script deliberately only declares the flags `book_command.build_command`
can ever emit. If the argv builder starts sending a flag this script doesn't
know about, argparse rejects it and exits 2 — that's the point: it keeps the
real flag surface and the adapter's assumptions about it from silently
drifting apart.

It fabricates a tiny, deterministic two-chapter book without calling any
LLM, printing the same `[TAG]` progress lines the real CLI prints
(`autogenbook/pipelines/book_pipeline.py`) and writing the same artifact
shapes: `structure_graph.json` (with `content_file_path` populated
incrementally, so `subprocess_runner`'s graph watcher has something to
find, and `graph.input_path`/`graph.input_sha256` stamped like the real
CLI's own drift check), `sections/<key>.md`, `kb_sources.json` (only when
`--kb-dir` is given), `<Title>.md`, `run_meta.json`, and `llm_usage.jsonl`.

`--resume` mirrors `book_pipeline.py`'s own short-circuit: if a previous
`structure_graph.json` exists and its `input_sha256` still matches, its
`nodes`/`edges` are loaded verbatim instead of re-derived from
`book_structure.json`/TXT - so a `summary` edited directly in that file
(issue #11's regenerate-with-a-prompt-modifier flow) survives into the
fabricated section content instead of being clobbered by a fresh rebuild.
Per leaf, a section whose output file already exists is skipped; `--export-
tex` writes stub `.tex`/`.pdf` files regardless of what was (or wasn't)
regenerated. A generated section whose title holds the word "issues" gets a review
(`section_reviews/<key>.json`) with one major and one minor issue, so a run
leaves review cards and the outline's issue filter to look at (issue #385).
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import re
import os
import sys
import time
from pathlib import Path

# Small but non-zero so tests can observe events streaming in over time
# (ordering, "a section event shows up mid-run", cancellation mid-run)
# without making the suite slow. Overridable for tests that want it to be
# effectively instantaneous or, conversely, long enough to cancel mid-run.
SIDECAR_NAME = "record.csl.json"  # engine.bibliography.sidecar.SIDECAR_NAME

STEP_SLEEP_S = float(os.environ.get("FAKE_CLI_STEP_SLEEP_S", "0.05"))


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="fake_cli")
    p.add_argument("--mode", choices=["book"], default="book")
    p.add_argument("-i", "--input", default="book_input.txt")
    p.add_argument("-o", "--out-dir", default="out")
    p.add_argument("-j", "--json", dest="json_path", default="book_structure.json")
    p.add_argument("--kb-dir", default=None)
    p.add_argument("--rebuild-kb", action="store_true")
    p.add_argument("--resume", action="store_true")

    g = p.add_mutually_exclusive_group()
    g.add_argument("--use-json", action="store_true")
    g.add_argument("--use-txt", action="store_true")

    p.add_argument("--no-tex", action="store_true")
    p.add_argument("--no-pdf", action="store_true")
    p.add_argument("--no-md", action="store_true")
    p.add_argument("--export-tex", action="store_true")
    p.add_argument("--export-docx", action="store_true")
    p.add_argument("--legacy-tex", action="store_true")
    p.add_argument("--audit-book", action="store_true")
    p.add_argument("--audit-book-mode", choices=["off", "warn", "strict"], default="warn")
    p.add_argument("--enable-web-rag", action="store_true")
    p.add_argument("--fail-fast-schema", action="store_true")
    p.add_argument("--no-bib-lookup", action="store_true")
    p.add_argument("--extended-reviews", action="store_true")
    p.add_argument("--ai-use", default=None)
    p.add_argument("--citation-style", default="")
    p.add_argument("--plan-only", action="store_true")
    p.add_argument("--plan-node", default=None)
    p.add_argument("--plan-hint", default=None)
    p.add_argument("--plan-instruction", default=None)
    p.add_argument("--check-citations", action="store_true")
    p.add_argument("--check-keys", default=None)
    p.add_argument("--digests", action="store_true")
    p.add_argument("--draft-digests", action="store_true")
    p.add_argument("--digest-keys", default=None)
    p.add_argument("--draft-alt-texts", action="store_true")
    p.add_argument("--figure-keys", default=None)

    return p.parse_args(argv)


def _default_book_json(input_path: Path) -> dict:
    title = "Fake Book"
    try:
        first_line = input_path.read_text(encoding="utf-8").splitlines()[0].strip()
        if first_line:
            title = first_line
    except OSError:
        pass
    return {
        "title": title,
        # Nested `childs` (not the flat, arbitrarily-keyed `chapters` shape
        # below) so `add_children` assigns real positional dash-joined keys
        # ("1", "2", ...) - matching `book_builder.py:
        # build_graph_from_book_json`'s actual key scheme regardless of
        # whether the book JSON came from `--use-json` or (as here) the
        # CLI's own outline="generate" structuring, since both paths funnel
        # through the same `build_graph_from_book_json`. Issue #58's
        # generate-mode drift check relies on a node's persisted `cli_key`
        # matching what `assign_positions` recomputes for it when nothing
        # has changed - a flat, non-positional key here would make that
        # check misfire on every generate-mode run, drift or not.
        "childs": [
            {"title": "Chapter One"},
            {"title": "Chapter Two"},
        ],
    }


def _fake_plan(args: argparse.Namespace, out_dir: Path) -> int:
    """`--plan-only` (issue #185): a deterministic proposal in `plan.json` -
    three chapters of two sections, or two sections under `--plan-node` in
    the structure `-j` gives; the hint's first line names the first chapter."""
    hint = Path(args.plan_hint).read_text(encoding="utf-8").splitlines() if args.plan_hint else []
    first = next((line.strip(" -#0123456789.") for line in hint if line.strip()), "Foundations")

    def sections(chapter: str) -> list[dict]:
        return [{"title": f"{chapter}: part {i}", "summary": "", "n_pages": 1.0, "children": []} for i in (1, 2)]

    if args.plan_node:
        structure = json.loads((out_dir / args.json_path).read_text(encoding="utf-8"))

        def convert(nodes: list[dict], prefix: str) -> list[dict]:
            out = []
            for index, node in enumerate(nodes, start=1):
                key = f"{prefix}-{index}" if prefix else str(index)
                children = sections(node["title"]) if key == args.plan_node else convert(node.get("childs") or [], key)
                out.append({"title": node["title"], "summary": "", "n_pages": node.get("n_pages"), "children": children})
            return out

        nodes = convert(structure.get("childs") or [], "")
    else:
        nodes = [
            {"title": title, "summary": f"About {title}.", "n_pages": 2.0, "children": sections(title)}
            for title in (first, "Methods", "Applications")
        ]
    (out_dir / "plan.json").write_text(json.dumps({"nodes": nodes, "node": args.plan_node}), encoding="utf-8")
    print("[JSON] Proposal ready", flush=True)
    return 0


_MARKER_RE = re.compile(r"\[(kb_\d+(?:[;,] *kb_\d+)*)\]")
CHECK_FLAG = "UNSUPPORTED"  # a paragraph with this word: the check judges its citations unsupported
CHECK_PARTIAL = "PARTLY"  # ... with this one: partly supported


def _fake_check(args: argparse.Namespace, out_dir: Path) -> int:
    """`--check-citations` (issue #386): per section (`--check-keys`, else every
    one), a citation record - each `[kbN]` marker, its paragraph, the KB excerpt
    and a verdict (`unsupported` in a paragraph holding `CHECK_FLAG`, else
    `supported`) - and the check's `unsupported_citation` issues in its review."""
    kb = json.loads((out_dir / "kb_sources.json").read_text(encoding="utf-8")) if (out_dir / "kb_sources.json").exists() else {}
    excerpts = {key: entry.get("excerpt", "") for key, entry in (kb.get("cite_keys") or {}).items()}
    wanted = [k for k in (args.check_keys or "").split(",") if k]
    paths = [out_dir / "sections" / f"{k}.md" for k in wanted] if wanted else sorted((out_dir / "sections").glob("*.md"))
    checked = []
    for number, path in enumerate(paths, start=1):
        if not path.exists():
            continue
        key = path.stem
        body = path.read_text(encoding="utf-8").replace("\r\n", "\n").strip()
        citations, issues, offset = [], [], 0
        for block in body.split("\n\n"):
            for match in _MARKER_RE.finditer(block):
                verdict = "unsupported" if CHECK_FLAG in block else "partial" if CHECK_PARTIAL in block else "supported"
                keys = [k.strip() for k in re.split(r"[;,]", match.group(1))]
                sentence = re.sub(r" ?" + _MARKER_RE.pattern, "", block).strip()
                citations.append({
                    "start": offset + match.start(), "end": offset + match.end(), "sentence": sentence,
                    "span": block, "at": match.start(),
                    "keys": [{"key": k, "excerpt": excerpts.get(k, ""), "verdict": verdict if excerpts.get(k) else None,
                              "reason": "" if verdict == "supported" else "The excerpt is about something else."} for k in keys],
                })
                if verdict == "unsupported":
                    issues.append({"type": "unsupported_citation", "severity": "major",
                                   "description": f"The cited excerpt does not state this ({', '.join(keys)}).",
                                   "required_fix": "Cite an excerpt that states it, or soften the claim.", "quote": sentence})
            offset += len(block) + 2
        record = out_dir / "section_citations" / f"{key}.json"
        record.parent.mkdir(parents=True, exist_ok=True)
        record.write_text(json.dumps({"version": 1, "citations": citations}), encoding="utf-8")
        review = out_dir / "section_reviews" / f"{key}_revised.json"
        review.parent.mkdir(parents=True, exist_ok=True)
        base = json.loads(review.read_text(encoding="utf-8")) if review.exists() else {"ok_to_keep": True, "issues": []}
        base["issues"] = [i for i in base.get("issues") or [] if i.get("type") != "unsupported_citation"] + issues
        review.write_text(json.dumps(base), encoding="utf-8")
        checked.append(key)
        print(f"[INFO] {number}/{len(paths)} Checked the citations of section '{key}'", flush=True)
        time.sleep(STEP_SLEEP_S)
    (out_dir / "run_meta.json").write_text(
        json.dumps({"status": "ok", "mode": "book", "run_kind": "check", "stats": {"checked": checked}, "args": vars(args)},
                   default=str),
        encoding="utf-8",
    )
    print("Hotovo.")
    return 0


def _basis(texts: list[str]) -> str:
    """`engine.digest.basis_hash`, the same bytes (kept in step by `tests/api/test_digests.py`)."""
    digest = hashlib.sha256()
    for text in texts:
        digest.update(text.replace("\r\n", "\n").strip().encode("utf-8"))
        digest.update(b"\x1e")
    return digest.hexdigest()[:32]


def _digest_entry(title: str, sections: list[tuple[str, str]]) -> dict:
    """A chapter digest shaped like `engine.digest.DigestOutcome.entry`: one summary sentence per
    section and one key term (`fake term <chapter>`) pointing to the chapter's first section."""
    chapter = sections[0][0].split("-")[0]
    return {
        "title": title,
        "summary": [{"text": f"Summary of {key}.", "section": key, "support": "supported"} for key, _ in sections],
        "terms": [{"term": f"fake term {chapter}", "definition": f"What chapter {chapter} calls its fake term.",
                   "section": sections[0][0], "support": "supported"}],
        "basis": _basis([body for _, body in sections]),
        "dropped": [{"kind": "terms", "reason": "quote_not_found", "term": "invented term", "definition": "x", "section": sections[0][0]}],
        "stats": {"summary": {"drafted": len(sections), "kept": len(sections)}, "terms": {"drafted": 2, "kept": 1, "quote_not_found": 1}},
        "drafted_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }


def _chapter_sections(nodes: dict, edges: list, sections_dir: Path, chapter: str) -> list[tuple[str, str]]:
    children: dict[str, list[str]] = {}
    for parent, child in edges:
        children.setdefault(parent, []).append(child)
    out, stack = [], [chapter]
    while stack:
        key = stack.pop(0)
        if children.get(key):
            stack = children[key] + stack
            continue
        path = sections_dir / f"{key}.md"
        if path.exists() and path.read_text(encoding="utf-8").strip():
            out.append((key, path.read_text(encoding="utf-8").replace("\r\n", "\n").strip()))
    return out


def _save_digests(out_dir: Path, entries: dict, *, keep: bool) -> None:
    path = out_dir / "digests.json"
    chapters = (json.loads(path.read_text(encoding="utf-8")).get("chapters") or {}) if keep and path.exists() else {}
    chapters.update(entries)
    path.write_text(json.dumps({"version": 1, "language": "en", "chapters": chapters}), encoding="utf-8")


def _fake_digests(args: argparse.Namespace, out_dir: Path) -> int:
    """`--draft-digests` (issue #449): a digest per chapter (`--digest-keys`, else every chapter
    with text) from the sections as they stand, into `digests.json`; nothing else."""
    graph = json.loads((out_dir / "structure_graph.json").read_text(encoding="utf-8"))
    nodes, edges = graph.get("nodes") or {}, graph.get("edges") or []
    chapters = [child for parent, child in edges if parent == "book"]
    wanted = [k for k in (args.digest_keys or "").split(",") if k] or chapters
    entries = {}
    for number, key in enumerate(wanted, start=1):
        sections = _chapter_sections(nodes, edges, out_dir / "sections", key)
        if key in chapters and sections:
            entries[key] = _digest_entry(str(nodes[key].get("title") or key), sections)
            print(f"[INFO] {number}/{len(wanted)} Summarised chapter '{key}'", flush=True)
            time.sleep(STEP_SLEEP_S)
    _save_digests(out_dir, entries, keep=True)
    (out_dir / "run_meta.json").write_text(
        json.dumps({"status": "ok", "mode": "book", "run_kind": "digest", "stats": {"drafted": sorted(entries)},
                    "finished_at": datetime.now(timezone.utc).isoformat(), "args": vars(args)}, default=str),
        encoding="utf-8",
    )
    print("Hotovo.")
    return 0


def _staged_figures(args: argparse.Namespace) -> dict[str, Path]:
    """Figure id -> image of every kept figure the staged sources' sidecars hold
    (`kb/<source>/.figures/figures.json`, `engine.figures.kb`): the only figures
    the engine prints or describes - a figure no staged source has is left out. (The
    engine also prints figures it mines itself from a source staged without a sidecar;
    the fake does not mine.)"""
    if not args.kb_dir:
        return {}
    found: dict[str, Path] = {}
    for manifest in sorted(Path(args.kb_dir).expanduser().resolve().glob("*/.figures/figures.json")):
        for entry in json.loads(manifest.read_text(encoding="utf-8")).get("figures") or []:
            image = manifest.parent / str(entry.get("asset") or "")
            if not entry.get("excluded") and image.is_file():
                found[str(entry["id"])] = image
    return found


def _render_figures(text: str, figures: dict[str, Path], out_dir: Path) -> str:
    """`![caption](fig:<id>)` as the engine prints it: the picture, copied to `out/figures/`, or
    nothing (with the engine's warning) when no staged source has the figure."""
    def one(match: re.Match[str]) -> str:
        key = match.group(2)
        image = figures.get(key)
        if image is None:
            print(f"[WARN] A section places figure {key}, which no source has; left out", flush=True)
            return ""
        (out_dir / "figures").mkdir(exist_ok=True)
        (out_dir / "figures" / f"{key}{image.suffix}").write_bytes(image.read_bytes())
        return f"![{match.group(1)}](figures/{key}{image.suffix})"

    return re.sub(r"!\[([^\]]*)\]\(fig:([A-Za-z0-9_]+)\)", one, text)


def _fake_alt_texts(args: argparse.Namespace, out_dir: Path) -> int:
    """`--draft-alt-texts` (issue #459): a drafted text alternative for each figure the sections
    place (`--figure-keys`, else every one), into `figure_alts.json`; nothing else."""
    placed: list[str] = []
    for path in sorted((out_dir / "sections").glob("*.md")):
        for key in re.findall(r"\]\(fig:([A-Za-z0-9_]+)\)", path.read_text(encoding="utf-8")):
            if key not in placed:
                placed.append(key)
    wanted = [k for k in (args.figure_keys or "").split(",") if k] or placed
    path = out_dir / "figure_alts.json"
    figures = (json.loads(path.read_text(encoding="utf-8")).get("figures") or {}) if path.exists() else {}
    staged = _staged_figures(args)
    skipped = [k for k in wanted if k in placed and k not in staged]
    if skipped:
        print(f"[WARN] Not drafted (a rebuilt table, excluded or without its picture): {', '.join(skipped)}", flush=True)
    for number, key in enumerate([k for k in wanted if k in placed and k in staged], start=1):
        figures[key] = {"alt": f"Three boxes in a row for {key}.", "state": "drafted", "drafted": True}
        print(f"[INFO] {number}/{len(wanted)} Drafted the text alternative of figure {key}", flush=True)
        # The engine saves after every figure: a run that dies leaves its drafts so far behind.
        path.write_text(json.dumps({"version": 1, "figures": figures}), encoding="utf-8")
        if os.environ.get("FAKE_CLI_FAIL_ERROR"):
            print(f"Chyba: {os.environ['FAKE_CLI_FAIL_ERROR']}", file=sys.stderr)
            return 1
        time.sleep(STEP_SLEEP_S)
    path.write_text(json.dumps({"version": 1, "figures": figures}), encoding="utf-8")
    (out_dir / "run_meta.json").write_text(
        json.dumps({"status": "ok", "mode": "book", "run_kind": "alt_text", "finished_at": datetime.now(timezone.utc).isoformat(),
                    "args": vars(args)}, default=str),
        encoding="utf-8",
    )
    print("Hotovo.")
    return 0


def _write_review(out_dir: Path, key: str) -> None:
    """A review with one major and one minor issue, quoting the section's fabricated text."""
    review = out_dir / "section_reviews" / f"{key}.json"
    review.parent.mkdir(parents=True, exist_ok=True)
    quote = f"Fake generated content for {key}."
    review.write_text(json.dumps({
        "ok_to_keep": False,
        "issues": [
            {"type": "coverage", "severity": "major", "description": "The section does not define its key term.",
             "required_fix": "Define the term where it first appears.", "quote": quote},
            {"type": "style", "severity": "minor", "description": "The opening sentence is vague.",
             "required_fix": "Say what the section covers.", "quote": ""},
        ],
        "suggested_edits": [], "retrieval_queries": [],
    }), encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)

    # For issue #76's regression test: LuaLaTeX/pandoc routinely write
    # non-UTF-8 bytes to stderr, which `subprocess_runner.py` merges into
    # stdout - simulate exactly that (one bad byte inline with an otherwise
    # normal `[TAG]` line) so tests can assert the reader thread survives
    # it (`errors="replace"`) instead of dying silently and hanging the run.
    if os.environ.get("FAKE_CLI_EMIT_BAD_BYTE") == "1":
        sys.stdout.buffer.write(b"[GEN] non-utf8 byte follows: \xff end\n")
        sys.stdout.buffer.flush()

    input_path = Path(args.input).expanduser().resolve()
    if not input_path.exists():
        print(f"Chyba: vstupni soubor neexistuje: {input_path}", file=sys.stderr)
        return 2
    input_sha256 = hashlib.sha256(input_path.read_bytes()).hexdigest()

    out_dir = Path(args.out_dir).expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    if args.plan_only:
        return _fake_plan(args, out_dir)
    if args.check_citations:
        return _fake_check(args, out_dir)
    if args.draft_digests:
        return _fake_digests(args, out_dir)
    if args.draft_alt_texts:
        return _fake_alt_texts(args, out_dir)
    sections_dir = out_dir / "sections"
    sections_dir.mkdir(parents=True, exist_ok=True)

    # Simulate the real CLI dying on its first LLM call: `book_pipeline.py`
    # catches the exception, writes `run_meta.json` with `status: "error"`
    # and `error: str(exc)` (`llm_usage.write_run_meta`) and exits 1. Lets
    # `GenerationService` tests exercise `run_errors.describe_cli_failure`
    # end to end with the exact text an OpenAI-client error produces.
    fail_error = os.environ.get("FAKE_CLI_FAIL_ERROR")
    if fail_error:
        print("[GEN] 1/2 Starting section 'Chapter One'")
        (out_dir / "run_meta.json").write_text(
            json.dumps(
                {
                    "status": "error",
                    "error": fail_error,
                    "mode": "book",
                    # `_finalize` only attributes a run_meta.json to this
                    # attempt if it finished after the attempt started.
                    "finished_at": datetime.now(timezone.utc).isoformat(),
                    "args": vars(args),
                },
                ensure_ascii=False,
                indent=2,
                default=str,
            ),
            encoding="utf-8",
        )
        print(f"Chyba: {fail_error}", file=sys.stderr)
        return 1

    # One chunk per file, shaped like `autogenbook.retrieval.kb_citations.
    # build_kb_index`'s real `kb_sources.json` (`cite_keys`/`rids`/`chunks`),
    # not the CLI's own richer per-chunk splitting - close enough for the API
    # to exercise its `kb_sources.json` parsing (source chunk counts, ragCitations).
    kb_chunks: list[dict] = []
    if args.kb_dir:
        kb_dir = Path(args.kb_dir).expanduser().resolve()
        print(f"[KB] Buduji/nactivam znalostni databazi z: {kb_dir}")
        time.sleep(STEP_SLEEP_S)
        # Sources are downloaded one file per `kb/<source_id>/<filename>`
        # subdirectory (`api.application.runs.GenerationService._download_sources`).
        # Each may carry a bibliographic-record sidecar (`record.csl.json`,
        # `engine.bibliography.sidecar`), which is never a KB document; a
        # malformed one fails the run (exit 2), so the worker's staging is
        # held to the engine's format.
        files = sorted(p for p in kb_dir.glob("*/*") if p.name != SIDECAR_NAME) if kb_dir.is_dir() else []
        for sidecar in sorted(kb_dir.glob(f"*/{SIDECAR_NAME}")) if kb_dir.is_dir() else []:
            data = json.loads(sidecar.read_text(encoding="utf-8"))
            record = data.get("record") or {}
            if not record.get("title") or data.get("status") not in {"verified", "suggested", "manual"}:
                print(f"Chyba: malformed bibliographic-record sidecar {sidecar}", file=sys.stderr)
                return 2
            print(f"[KB] record of {sidecar.parent.name}: {data['status']}")
        cite_keys: dict[str, dict] = {}
        rids: dict[str, dict] = {}
        for index, path in enumerate(files, start=1):
            if not path.is_file():
                continue
            rid = f"kb{index}"
            # `kb_<n>`: a key the editor reads as a citation (it needs the `kb_` prefix).
            cite_key = f"kb_{index}"
            entry = {
                "source_path": str(path),
                "loc": "chunk 1",
                "rid": rid,
                "cite_key": cite_key,
                "excerpt": f"Fake excerpt from {path.name}",
            }
            kb_chunks.append(entry)
            summary_entry = {"source_path": entry["source_path"], "loc": entry["loc"], "excerpt": entry["excerpt"]}
            cite_keys[cite_key] = summary_entry
            rids[rid] = summary_entry
        (out_dir / "kb_sources.json").write_text(
            json.dumps(
                {"cite_keys": cite_keys, "rids": rids, "page_keys": {}, "chunks": kb_chunks},
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        print(f"[KB] Hotovo. Pocet chunku: {len(kb_chunks)}")
    else:
        print("[KB] --kb-dir nebyl zadan. RAG bude vypnut.")

    graph_path = out_dir / "structure_graph.json"

    # Mirrors `book_pipeline.py`'s own `--resume` short-circuit: when a
    # previous `structure_graph.json` exists and its `input_sha256` still
    # matches, resume loads that graph's `nodes`/`edges` verbatim (never
    # re-derived from `book_structure.json`/TXT) - the one thing that makes
    # a `regenerate_section` run's edited `summary` (the prompt modifier)
    # actually reach the fabricated section content below instead of being
    # clobbered by a fresh rebuild.
    resumed = False
    nodes: dict[str, dict] = {}
    edges: list[list[str]] = []
    if args.resume and graph_path.exists():
        existing = json.loads(graph_path.read_text(encoding="utf-8"))
        stored_sha256 = str((existing.get("graph") or {}).get("input_sha256") or "").strip()
        if not stored_sha256 or stored_sha256 == input_sha256:
            print(f"[RESUME] Nacitam ulozenou strukturu z: {graph_path}")
            nodes = existing.get("nodes") or {}
            edges = existing.get("edges") or []
            resumed = True
        else:
            print("[RESUME] Preskakuji --resume: vstupni soubor byl zmenen.")

    if resumed:
        title = str(nodes.get("book", {}).get("title") or "Fake Book")
    else:
        json_path = Path(args.json_path).expanduser()
        if not json_path.is_absolute():
            # Mirrors book_pipeline.py: a relative -j path resolves against
            # out_dir, not the process cwd.
            json_path = out_dir / json_path

        if args.use_json and json_path.exists():
            print(f"[JSON] Nacitam existujici strukturu: {json_path}")
            book_json = json.loads(json_path.read_text(encoding="utf-8"))
        else:
            print("[JSON] Generuji novou strukturu z TXT vstupu")
            time.sleep(STEP_SLEEP_S)
            book_json = _default_book_json(input_path)
            json_path.parent.mkdir(parents=True, exist_ok=True)
            json_path.write_text(json.dumps(book_json, ensure_ascii=False, indent=2), encoding="utf-8")

        title = book_json.get("title") or "Fake Book"
        summary = book_json.get("summary") or ""

        nodes = {"book": {"title": title, "summary": summary}}
        edges = []

        # `childs` (nested, dash-keyed "1", "1-2", ...) is the shape
        # `StructureBuilder.build` produces for `--use-json` runs - mirrors
        # `book_builder.py:build_graph_from_book_json`'s key scheme exactly, so
        # a key here matches the outline's own `assign_positions` cli_key. Falls
        # back to the older flat "chapters" mock shape (`_default_book_json`)
        # when there's no real outline behind this run.
        def add_children(parent_key: str, children: list[dict]) -> None:
            for i, child in enumerate(children, start=1):
                key = str(i) if parent_key == "book" else f"{parent_key}-{i}"
                nodes[key] = {
                    "title": str(child.get("title", key)).strip(),
                    "summary": str(child.get("summary", "")).strip(),
                }
                # Carried onto the graph node like `build_graph_from_book_json`
                # does (issue #113) so the API's regenerate/retry lock sync has
                # the same graph shape to work on. Deliberately *not* honoured
                # below - every leaf still gets fake content - so the API's own
                # import-time skip for locked rows is what the tests exercise.
                if child.get("content_locked"):
                    nodes[key]["content_locked"] = True
                    nodes[key]["structure_locked"] = True
                if child.get("content_file"):
                    nodes[key]["content_file"] = str(child["content_file"])
                edges.append([parent_key, key])
                nested = [c for c in (child.get("childs") or []) if isinstance(c, dict)]
                if nested:
                    add_children(key, nested)

        childs = [c for c in (book_json.get("childs") or []) if isinstance(c, dict)]
        if childs:
            add_children("book", childs)
            if os.environ.get("FAKE_CLI_SUBDIVIDE") == "1":
                # Like the engine's subdivision: the first leaf gets two sub-sections of its
                # own, which the API imports into the outline (issue #237).
                parents = {parent for parent, _ in edges}
                leaf = next(key for key in nodes if key != "book" and key not in parents)
                for i in (1, 2):
                    nodes[f"{leaf}-{i}"] = {"title": f"{nodes[leaf]['title']} - part {i}", "summary": ""}
                    edges.append([leaf, f"{leaf}-{i}"])
        else:
            chapters = book_json.get("chapters") or [
                {"key": "ch1", "title": "Chapter One"},
                {"key": "ch2", "title": "Chapter Two"},
            ]
            for chapter in chapters:
                key = chapter["key"]
                nodes[key] = {"title": chapter.get("title", key)}
                edges.append(["book", key])

    # Leaves are the only nodes that get generated content - anything else
    # is a parent kept only for the tree shape, exactly like the real CLI.
    parent_keys = {parent for parent, _ in edges}
    leaf_keys = [key for key in nodes if key != "book" and key not in parent_keys]

    def save_graph() -> None:
        graph_path.write_text(
            json.dumps(
                {
                    "graph": {"input_path": str(input_path), "input_sha256": input_sha256},
                    "nodes": nodes,
                    "edges": edges,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )

    save_graph()
    print("[SUBDIVIDE] Trvani: 0.0s")

    total = len(leaf_keys)
    staged_figures = _staged_figures(args)
    generated: list[str] = []
    md_parts = [f"# {title}\n"]
    for i, key in enumerate(leaf_keys, start=1):
        node_title = nodes[key].get("title", key)
        section_path = sections_dir / f"{key}.md"

        if args.resume and section_path.exists():
            print(f"[RESUME] Preskakuji jiz vygenerovanou sekci '{node_title}'")
        else:
            print(f"[GEN] {i}/{total} Starting section '{node_title}'")
            time.sleep(STEP_SLEEP_S)
            content = f"## {node_title}\n\nFake generated content for {key}.\n"
            section_summary = str(nodes[key].get("summary") or "").strip()
            if section_summary:
                content += f"\n{section_summary}\n"
            if i == 1 and kb_chunks:
                content += f"\nSee [{kb_chunks[0]['cite_key']}] for details.\n"
            section_path.write_text(content, encoding="utf-8")
            generated.append(key)
            if re.search(r"\bissues\b", str(node_title), re.IGNORECASE):
                _write_review(out_dir, key)

        nodes[key]["content_file_path"] = str(section_path)
        save_graph()
        print(f"[GEN] {i}/{total} Generated section '{node_title}'")
        md_parts.append(_render_figures(section_path.read_text(encoding="utf-8"), staged_figures, out_dir))

    if args.digests and generated:
        # Like the engine's `--digests`: a digest for each chapter this run wrote a section of. The
        # authors' entries the API staged stay; one a person wrote or touched is never redrafted.
        path = out_dir / "digests.json"
        staged = (json.loads(path.read_text(encoding="utf-8")).get("chapters") or {}) if path.exists() else {}
        if not resumed:
            staged = {k: v for k, v in staged.items() if v.get("source")}
            path.write_text(json.dumps({"version": 1, "language": "en", "chapters": staged}), encoding="utf-8")
        entries = {}
        only = {k for k in (args.digest_keys or "").split(",") if k}  # issue #484: a regenerate's chapter
        for chapter in [child for parent, child in edges if parent == "book"]:
            if (staged.get(chapter) or {}).get("edited") or (only and chapter not in only):
                continue
            sections = _chapter_sections(nodes, edges, sections_dir, chapter)
            if any(key in generated for key, _ in sections):
                entries[chapter] = _digest_entry(str(nodes[chapter].get("title") or chapter), sections)
                print(f"[INFO] Summarising chapter '{nodes[chapter].get('title')}'")
        _save_digests(out_dir, entries, keep=True)
    if args.digests and (out_dir / "digests.json").exists():
        chapters = json.loads((out_dir / "digests.json").read_text(encoding="utf-8")).get("chapters") or {}
        for entry in chapters.values():
            md_parts.append("### Summary\n\n" + " ".join(s.get("text", "") for s in entry.get("summary") or []) + "\n")
    print("[MD] Skladam finalni Markdown vystup")
    time.sleep(STEP_SLEEP_S)
    if not args.no_md:
        (out_dir / f"{title}.md").write_text("\n".join(md_parts), encoding="utf-8")

    if args.export_tex:
        print("[LATEX] Exportuji TeX")
        time.sleep(STEP_SLEEP_S)
        (out_dir / f"{title}.tex").write_text(
            "\\documentclass{article}\n\\begin{document}\nFake\n\\end{document}\n",
            encoding="utf-8",
        )
        if not args.no_pdf:
            print("[PDF] Kompiluji PDF")
            time.sleep(STEP_SLEEP_S)
            (out_dir / f"{title}.pdf").write_bytes(b"%PDF-1.4\n% fake pdf for tests\n")

    if args.export_docx:
        print("[DOCX] Word document written")
        time.sleep(STEP_SLEEP_S)
        (out_dir / f"{title}.docx").write_bytes(b"PK\x03\x04 fake docx for tests")

    run_meta = {"status": "ok", "mode": "book", "args": vars(args)}
    (out_dir / "run_meta.json").write_text(
        json.dumps(run_meta, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
    )
    (out_dir / "llm_usage.jsonl").write_text(
        json.dumps({"event": "usage", "tokens": 0, "cost_usd": 0.0}) + "\n",
        encoding="utf-8",
    )

    print("[TOKENS] Celkem spotrebovano tokenu: 0")
    print("[COST] Celkova cena: $0.000000")
    print("Hotovo.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
