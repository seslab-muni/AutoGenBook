"""Engine benchmark: run the old and/or the new engine on the same inputs and compare.

Each run gets a fresh work dir laid out like the API's (`book_input.txt`, or
the bench's `input_file` for a `"mode": "paper"`/`"presentation"` bench,
`kb/<source_id>/<file>`, optional `out/book_structure.json`) and is started with
the exact argv/env/cwd the API uses (`api/infrastructure/cli/book_command.py:
build_command`) through the API's own process driver
(`api/infrastructure/cli/subprocess_runner.py:run`), so stdout parsing and the
section watcher behave exactly as in production.

Usage (from the repo root; see docs/ENGINE_REWRITE.md appendix A):

    # one engine
    python scripts/bench_engines.py --engine old --input input/bench/cs_book --out output/bench/x
    python scripts/bench_engines.py --engine new --input input/bench/en_book --concurrency 4
    python scripts/bench_engines.py --engine fake --input input/bench/cs_book   # tests/api/fake_cli.py, no key

    # old vs new on the same input, with the blind pairwise judge
    python scripts/bench_engines.py --compare --input input/bench/en_book --concurrency 1,4 --judge

    # concurrency sweep of the new engine (throughput and error/429 rate per level)
    python scripts/bench_engines.py --engine new --input input/bench/en_book --sweep 1,2,4,8

    # smoke-test the whole harness without any key: new engine against the fake LLM
    python scripts/bench_engines.py --engine new --input input/bench/en_book --fake-llm --judge

    # model sweep: one new-engine run per model (model@reasoning-effort), each judged
    # blind against the first, plus a per-section language-error audit
    python scripts/bench_engines.py --input input/bench/en_book --concurrency 2 --judge \
        --models gpt-oss-120b@low,glm-5.3,qwen3.8-flash-next@none \
        --judge-model kimi-k3.1-pro,glm-5.3 --language-audit English --reuse

LLM settings come from the usual environment (`AUTOGENBOOK_LLM_BASE_URL`,
`AUTOGENBOOK_LLM_API_KEY`/`OPENROUTER_API_KEY`, `AUTOGENBOOK_LLM_MODEL`,
`AUTOGENBOOK_LLM_MINI_MODEL`); both engines see the same values. The judge
model is `--judge-model`, else `AUTOGENBOOK_JUDGE_MODEL`, else the mini model;
pick a model from a different family than the one that wrote the texts (a comma
list lets a model sweep skip the judge for pairs it took part in).
`AUTOGENBOOK_LLM_REASONING_EFFORT` is forwarded to the new engine only (the
API's allow-list does not carry it and the old engine has no such setting);
the report notes say so.

Output: `report.md` + `report.json` under `--out` (default
`output/bench/<timestamp>/`), plus every run's work dir and stdout log.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import math
import os
import random
import re
import shutil
import sys
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from engine.spec.language import language_mismatch, normalize_language  # noqa: E402

from engine.polish.typography import findings as typography_findings  # noqa: E402

ENTRYPOINTS = {
    "old": REPO_ROOT / "main.py",
    "new": REPO_ROOT / "run_engine.py",
    "fake": REPO_ROOT / "tests" / "api" / "fake_cli.py",
}

# Page budget metric, shared with engine/pipeline/length.py: a page is 40 typeset
# lines of ~90 characters; a Markdown paragraph is one source line, so each
# non-blank line counts as ceil(len / 90) typeset lines.
LINES_PER_PAGE = 40
CHARS_PER_LINE = 90
PAGE_TOLERANCE = 0.25
SLIDE_LINES = 10  # presentations: max non-empty lines per slide (old engine's limit)
RUN_RECORD = "bench_run.json"  # a finished run's RunRecord, in its work dir (for --reuse)

_CITE_TOKEN_RE = re.compile(r"\[([A-Za-z0-9_.:-]+)\]")
_LATEX_CITE_RE = re.compile(r"\\cite[pt]?\*?(?:\[[^\]]*\])?\{([^}]*)\}")
_RID_RE = re.compile(r"RID:[A-Za-z0-9_.:-]+")
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$", re.MULTILINE)
_WORD_RE = re.compile(r"\w+", re.UNICODE)


class _SettingsStub:
    """The four attributes `book_command.build_command` reads from `Settings`."""

    def __init__(self, entrypoint: Path, extract_cache: Path) -> None:
        self.cli_python = sys.executable
        self.cli_entrypoint = str(entrypoint)
        self.repo_root = str(REPO_ROOT)
        self.kb_extract_cache_dir = str(extract_cache)


@dataclass
class RunRecord:
    engine: str
    label: str
    work_dir: str
    exit_code: int
    wall_s: float
    concurrency: int | None = None
    stage_counts: dict[str, int] = field(default_factory=dict)
    usage: dict[str, Any] = field(default_factory=dict)
    quality: dict[str, Any] = field(default_factory=dict)
    fake_llm_requests: int | None = None
    model: str | None = None  # the writer's model id, so a judge never grades its own text


# ------------------------------------------------------------------ running
def prepare_work_dir(template: Path, dest: Path) -> dict[str, Any]:
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)
    bench = json.loads((template / "bench.json").read_text(encoding="utf-8")) if (template / "bench.json").exists() else {}
    input_file = bench.get("input_file", "book_input.txt")
    shutil.copy2(template / input_file, dest / input_file)
    if (template / "kb").is_dir():
        shutil.copytree(template / "kb", dest / "kb")
    if (template / "book_structure.json").exists():
        (dest / "out").mkdir(exist_ok=True)
        shutil.copy2(template / "book_structure.json", dest / "out" / "book_structure.json")
        bench["outline"] = "project"  # a shipped structure pins the outline, whatever bench.json says
    return bench


def _mode_argv(argv: list[str], bench: dict[str, Any], work_dir: Path, output_format: str) -> list[str]:
    """The API only builds book argv; other modes reuse it with the old CLI's
    `--mode <mode> -i <input>` (both engines accept that) and that mode's
    output switches (paper writes .tex/.pdf unless told not to)."""
    mode = bench["mode"]
    out = list(argv)
    out[out.index("--mode") + 1] = mode
    out[out.index("-i") + 1] = str(work_dir / bench.get("input_file", f"{mode}_input.txt"))
    out = [a for a in out if a not in {"--export-tex", "--no-tex", "--no-pdf"}]
    if mode == "presentation":
        # Both engines: deck Markdown always, PPTX always, Beamer for latex/pdf.
        out += ["--presentation-pptx"]
        out += {"latex": ["--presentation-tex", "--no-pdf"], "pdf": ["--presentation-tex"]}.get(output_format, [])
        return out
    out += {"markdown": ["--no-tex", "--no-pdf"], "latex": ["--no-pdf"]}.get(output_format, [])
    return out


def run_one(
    engine: str,
    template: Path,
    work_dir: Path,
    *,
    concurrency: int | None,
    context_mode: str | None,
    output_format: str | None,
    timeout_s: float,
    extra_args: list[str],
    model: str | None = None,
    effort: str | None = None,
    label: str | None = None,
) -> RunRecord:
    from api.domain.models import RunOptions
    from api.infrastructure.cli import book_command, subprocess_runner

    bench = prepare_work_dir(template, work_dir)
    options = RunOptions(
        outline=bench.get("outline", "generate"),
        output_format=output_format or bench.get("output_format", "markdown"),
        llm_model=model or os.environ.get("AUTOGENBOOK_LLM_MODEL") or None,
    )
    settings = _SettingsStub(ENTRYPOINTS[engine], work_dir.parent / "_extract_cache")
    argv, env, cwd = book_command.build_command(
        work_dir, options, settings, author=os.environ.get("AUTOGENBOOK_BOOK_AUTHOR", "Benchmark")
    )
    if bench.get("mode", "book") != "book":
        argv = _mode_argv(argv, bench, work_dir, options.output_format)
    if engine == "new":
        if concurrency is not None:
            argv += ["--concurrency", str(concurrency)]
        if context_mode:
            argv += ["--context-mode", context_mode]
        # Engine-only knobs the API's allow-list would drop; forwarded so a bench
        # run can select embedding/rerank models and the reasoning effort
        # without touching the API.
        for key, value in os.environ.items():
            if key.startswith(("AUTOGENBOOK_EMBED", "AUTOGENBOOK_RERANK", "AUTOGENBOOK_DENSE", "AUTOGENBOOK_LLM_REASONING_EFFORT")):
                env[key] = value
        if effort is not None:  # a model sweep's per-model effort; "" = the model's default
            env["AUTOGENBOOK_LLM_REASONING_EFFORT"] = effort
    argv += extra_args
    stage_counts: dict[str, int] = {}

    def on_event(event: Any) -> None:
        stage_counts[event.stage] = stage_counts.get(event.stage, 0) + 1

    print(f"[bench] {engine}: {' '.join(argv[1:])}", file=sys.stderr, flush=True)
    t0 = time.perf_counter()
    exit_code = subprocess_runner.run(argv, env, cwd, work_dir, on_event, timeout_s=timeout_s)
    wall = time.perf_counter() - t0
    out_dir = work_dir / "out"
    record = RunRecord(
        engine=engine,
        label=label or (f"{engine}" + (f"@c{concurrency}" if concurrency else "")),
        work_dir=str(work_dir),
        exit_code=exit_code,
        wall_s=round(wall, 2),
        concurrency=concurrency,
        model=options.llm_model,
        stage_counts=stage_counts,
        usage=collect_usage(out_dir),
        quality=quality_metrics(out_dir),
    )
    (work_dir / RUN_RECORD).write_text(json.dumps(record.__dict__, ensure_ascii=False, indent=2), encoding="utf-8")
    return record


def reuse_run(work_dir: Path) -> RunRecord | None:
    """The record a finished run left in its work dir (`--reuse`), metrics recomputed."""
    path = work_dir / RUN_RECORD
    if not path.exists():
        return None
    record = RunRecord(**json.loads(path.read_text(encoding="utf-8")))
    if record.exit_code != 0:  # a failed run is run again, not silently left out of judging
        return None
    record.usage = collect_usage(work_dir / "out")
    record.quality = quality_metrics(work_dir / "out")
    return record


def parse_models(value: str) -> list[tuple[str, str | None]]:
    """`--models gpt-oss-120b@low,glm-5.3,qwen3.8-flash-next@none` -> [(model, effort)];
    no `@` = the effort from the environment, `@default` = none sent."""
    out: list[tuple[str, str | None]] = []
    for item in value.split(","):
        model, _, effort = item.strip().partition("@")
        if model:
            out.append((model, None if not effort else ("" if effort == "default" else effort)))
    return out


# -------------------------------------------------------------------- usage
def collect_usage(out_dir: Path) -> dict[str, Any]:
    """Requests/tokens/cost from `llm_usage.jsonl` (both engines' formats),
    cross-checked with `run_meta.json` totals. The old engine logs only the
    last call of each agent run, so its request count is a lower bound."""
    requests = prompt = completion = total = 0
    cost = 0.0
    cost_known = False
    errors = rate_limited = 0
    structured = repairs = retries = 0
    path = out_dir / "llm_usage.jsonl"
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if rec.get("event") == "usage":  # fake_cli placeholder line
                continue
            requests += 1
            # New engine ledger only: JSON repair calls and transport retries.
            label = str(rec.get("label") or "")
            first_attempt = int(rec.get("attempt") or 1) == 1
            if label.endswith(".repair"):
                repairs += first_attempt
            elif first_attempt and rec.get("kind") in {"chat", "chat_stream"} and rec.get("response_format") in {"json_schema", "json_object", "text"}:
                structured += 1
            retries += not first_attempt
            usage = rec.get("usage") or {}
            p = int(usage.get("prompt_tokens") or 0)
            c = int(usage.get("completion_tokens") or 0)
            t = int(usage.get("total_tokens") or (p + c))
            prompt += p
            completion += c
            total += t
            if isinstance(rec.get("cost_usd"), (int, float)):
                cost += float(rec["cost_usd"])
                cost_known = True
            status = rec.get("status")
            if isinstance(status, int) and status >= 400 or rec.get("error"):
                errors += 1
            if status == 429:
                rate_limited += 1
    meta_tokens = meta_cost = None
    meta_path = out_dir / "run_meta.json"
    if meta_path.exists():
        with contextlib.suppress(ValueError):
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            tv = [v for v in (meta.get("token_totals") or {}).values() if isinstance(v, (int, float))]
            cv = [v for v in (meta.get("cost_totals_usd") or {}).values() if isinstance(v, (int, float))]
            meta_tokens = int(sum(tv)) if tv else None
            meta_cost = float(sum(cv)) if cv else None
    return {
        "requests": requests,
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "total_tokens": total or (meta_tokens or 0),
        "cost_usd": round(cost, 6) if cost_known else meta_cost,
        "errors": errors,
        "rate_limited": rate_limited,
        "retries": retries,
        "json_repairs": repairs,
        "json_repair_rate": round(repairs / structured, 3) if structured else None,
        "run_meta_tokens": meta_tokens,
    }


# ------------------------------------------------------------------ quality
def effective_lines(text: str) -> int:
    return sum(max(1, math.ceil(len(line.strip()) / CHARS_PER_LINE)) for line in text.splitlines() if line.strip())


def _leaves(graph: dict[str, Any]) -> list[str]:
    parents = {p for p, _ in graph.get("edges") or []}
    children: dict[str, list[str]] = {}
    for p, c in graph.get("edges") or []:
        children.setdefault(p, []).append(c)
    order: list[str] = []

    def walk(key: str) -> None:
        for child in children.get(key, []):
            if child in parents:
                walk(child)
            else:
                order.append(child)

    root = "book" if "book" in (graph.get("nodes") or {}) else next(iter(graph.get("nodes") or {"book": 0}))
    walk(root)
    return order


def _dfs(graph: dict[str, Any]) -> list[tuple[str, int]]:
    children: dict[str, list[str]] = {}
    for p, c in graph.get("edges") or []:
        children.setdefault(p, []).append(c)
    out: list[tuple[str, int]] = []

    def walk(key: str, depth: int) -> None:
        for child in children.get(key, []):
            out.append((child, depth))
            walk(child, depth + 1)

    root = "book" if "book" in (graph.get("nodes") or {}) else next(iter(graph.get("nodes") or {"book": 0}))
    walk(root, 1)
    return out


def section_text(out_dir: Path, key: str, node: dict[str, Any]) -> str | None:
    for candidate in (out_dir / "sections" / f"{key}.md", out_dir / "sections" / f"{key}.tex"):
        if candidate.exists():
            return candidate.read_text(encoding="utf-8", errors="replace")
    return None


def citation_tokens(text: str, known: set[str]) -> list[str]:
    tokens: list[str] = []
    for tok in _CITE_TOKEN_RE.findall(text):
        if tok in known or tok.startswith(("kb_", "web_", "RID:")):
            tokens.append(tok)
    for group in _LATEX_CITE_RE.findall(text):
        tokens.extend(k.strip() for k in group.split(",") if k.strip())
    for rid in _RID_RE.findall(text):
        if rid not in tokens:
            tokens.append(rid)
    return tokens


def _paragraphs(text: str) -> list[str]:
    return [p.strip() for p in re.split(r"\n\s*\n", text) if len(_WORD_RE.findall(p)) >= 30]


def _shingles(text: str, n: int = 5) -> set[tuple[str, ...]]:
    words = [w.casefold() for w in _WORD_RE.findall(text)]
    return {tuple(words[i : i + n]) for i in range(max(0, len(words) - n + 1))}


def _lcs(a: list[str], b: list[str]) -> int:
    prev = [0] * (len(b) + 1)
    for x in a:
        cur = [0]
        for j, y in enumerate(b, 1):
            cur.append(prev[j - 1] + 1 if x == y else max(prev[j], cur[j - 1]))
        prev = cur
    return prev[-1]


def _norm_title(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[*_`#]", "", text)).strip().casefold()


def quality_metrics(out_dir: Path) -> dict[str, Any]:
    graph_path = out_dir / "structure_graph.json"
    if not graph_path.exists():
        return {"error": "no structure_graph.json"}
    graph = json.loads(graph_path.read_text(encoding="utf-8"))
    nodes = graph.get("nodes") or {}
    kb = {}
    if (out_dir / "kb_sources.json").exists():
        kb = json.loads((out_dir / "kb_sources.json").read_text(encoding="utf-8"))
    known = set((kb.get("cite_keys") or {}).keys()) | set((kb.get("rids") or {}).keys())

    leaves = _leaves(graph)
    # Presentations: n_pages counts slides, so the budget is the old engine's
    # 10-line slide limit instead of 40 typeset lines per page.
    is_deck = graph.get("graph", {}).get("doc_type") == "presentation" or (out_dir / "presentation_structure.json").exists()
    in_budget = 0
    deviations: list[float] = []
    cites_total = cites_resolved = 0
    unknown: set[str] = set()
    language = str(graph.get("graph", {}).get("language") or "en")
    language_findings = 0
    words = 0
    paragraphs: list[tuple[str, set[tuple[str, ...]]]] = []
    present = 0
    language = normalize_language(str((graph.get("graph") or {}).get("language") or ""))
    wrong_language = 0
    for key in leaves:
        node = nodes.get(key) or {}
        text = section_text(out_dir, key, node)
        if text is None:
            continue
        present += 1
        wrong_language += bool(language and language_mismatch(text, language))
        if is_deck:
            lines = sum(1 for line in text.splitlines() if line.strip())
            deviations.append(max(0, lines - SLIDE_LINES) / SLIDE_LINES)
            in_budget += int(lines <= SLIDE_LINES)
        else:
            target = max(1.0, float(node.get("n_pages") or 1.0) * LINES_PER_PAGE)
            actual = effective_lines(text)
            deviations.append(abs(actual - target) / target)
            if abs(actual - target) <= PAGE_TOLERANCE * target:
                in_budget += 1
        language_findings += sum(typography_findings(text, language).values())
        words += len(re.findall(r"\w+", text))
        for tok in citation_tokens(text, known):
            cites_total += 1
            if tok in known:
                cites_resolved += 1
            else:
                unknown.add(tok)
        for para in _paragraphs(text):
            paragraphs.append((key, _shingles(para)))
    duplicated = 0
    for i, (key_i, sh_i) in enumerate(paragraphs):
        for key_j, sh_j in paragraphs[:i] + paragraphs[i + 1 :]:
            if key_j == key_i or not sh_i or not sh_j:
                continue
            if len(sh_i & sh_j) / len(sh_i | sh_j) >= 0.5:
                duplicated += 1
                break

    heading_match = None
    finals = [p for p in out_dir.glob("*.md") if p.name not in {"README.md", "abstract.md"} and not p.name.endswith("_narration.md")]
    if finals:
        final = max(finals, key=lambda p: p.stat().st_size).read_text(encoding="utf-8", errors="replace")
        headings = [_norm_title(h) for _lvl, h in _HEADING_RE.findall(final)]
        order = leaves if is_deck else [k for k, _d in _dfs(graph)]  # a deck shows only the slides
        expected = [_norm_title(str((nodes.get(k) or {}).get("title") or "")) for k in order]
        expected = [e for e in expected if e]
        heading_match = round(_lcs(expected, headings) / len(expected), 3) if expected else None

    return {
        "leaves": len(leaves),
        "sections_present": present,
        "page_budget_in_range": round(in_budget / present, 3) if present else None,
        "page_budget_mean_abs_dev": round(sum(deviations) / len(deviations), 3) if deviations else None,
        "citations": cites_total,
        "citation_resolution_rate": round(cites_resolved / cites_total, 3) if cites_total else None,
        "unknown_citations": len(unknown),
        "duplicated_paragraph_rate": round(duplicated / len(paragraphs), 3) if paragraphs else 0.0,
        # Sections not written in the document's language (engine.spec.language.language_mismatch).
        "wrong_language_sections": wrong_language if language else None,
        "heading_structure_match": heading_match,
        # What the deterministic typography layer (engine.polish.typography) would
        # still change, per 1,000 words of the final sections: 0 when it ran.
        "language_findings_per_1k_words": round(1000 * language_findings / words, 2) if words else None,
    }


# -------------------------------------------------------------------- judge
CRITERIA = ("grounding", "coherence", "pedagogy", "adherence", "language")
JUDGE_SCHEMA = {
    "type": "object",
    "properties": {
        "winner": {"enum": ["A", "B", "tie"]},
        **{crit: {"enum": ["A", "B", "tie"]} for crit in CRITERIA},
        "reason": {"type": "string"},
    },
    "required": ["winner", *CRITERIA, "reason"],
}

def resolve_judge_model(flag: str | None, env: Any) -> str:
    """`--judge-model`, then AUTOGENBOOK_JUDGE_MODEL, then the mini and the main model."""
    for value in (flag, env.get("AUTOGENBOOK_JUDGE_MODEL"), env.get("AUTOGENBOOK_LLM_MINI_MODEL"), env.get("AUTOGENBOOK_LLM_MODEL")):
        if value and value.strip():
            return value.strip()
    return "openai/gpt-5-mini"


def pick_judge(candidates: str, contestants: set[str]) -> str:
    """The first model of a comma list that wrote neither text (a judge prefers its own prose)."""
    models = [m.strip() for m in candidates.split(",") if m.strip()]
    for model in models:
        if model not in contestants:
            return model
    return models[0]


JUDGE_PROMPT = """You compare two versions of the same book section written by two different systems.
Judge them blind on five criteria and pick an overall winner:
- grounding: claims are supported by the cited sources, citations look real and specific;
- coherence: the section fits between its neighbours (titles below) without repeating them;
- pedagogy: clear explanations, good examples, appropriate for the target readers;
- adherence: covers what the section summary asks for, at the requested length;
- language: grammar, spelling, word choice and natural, idiomatic phrasing in the book's language
  (no calques from English, no awkward or invented words, consistent terminology).
Book: {book_title}. Target readers: {readers}.
Section title: {title}
Section summary: {summary}
Previous section: {prev_title}. Next section: {next_title}.

=== Version A ===
{a}

=== Version B ===
{b}

Answer with JSON only. Schema name: JudgeVerdict
```json
{schema}
```"""

LANGUAGE_SCHEMA = {
    "type": "object",
    "properties": {
        "errors": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "quote": {"type": "string"},
                    "type": {"enum": ["grammar", "spelling", "word_choice", "unnatural", "calque", "wrong_language"]},
                    "fix": {"type": "string"},
                },
                "required": ["quote", "type", "fix"],
            },
        },
        "naturalness": {"type": "integer", "minimum": 1, "maximum": 5},
    },
    "required": ["errors", "naturalness"],
}

LANGUAGE_PROMPT = """You are a meticulous native-speaker copy editor of {language} university textbooks.
List every language error in the text below: grammar (agreement, case, aspect), spelling and
punctuation, wrong word choice, unnatural or awkward phrasing, calques from English, and passages
in the wrong language (English left in a {language} text; quoted source titles and established
technical terms do not count). Quote each error verbatim (at most 12 words) and give the fix.
Do not report style preferences, content or factual issues. Then rate overall naturalness
1 (machine-like) to 5 (reads like a careful native author). Citation markers like [kb_x] are not errors.

=== Text ===
{text}

Answer with JSON only. Schema name: LanguageAudit
```json
{schema}
```"""


def _section_samples(run: RunRecord) -> list[dict[str, Any]]:
    out_dir = Path(run.work_dir) / "out"
    graph = json.loads((out_dir / "structure_graph.json").read_text(encoding="utf-8"))
    nodes = graph.get("nodes") or {}
    leaves = _leaves(graph)
    samples = []
    for i, key in enumerate(leaves):
        node = nodes.get(key) or {}
        text = section_text(out_dir, key, node)
        if text is None:
            continue
        samples.append(
            {
                "key": key,
                "pos": i / max(1, len(leaves) - 1),
                "title": str(node.get("title") or ""),
                "summary": str(node.get("summary") or ""),
                "prev": str((nodes.get(leaves[i - 1]) or {}).get("title") or "-") if i > 0 else "-",
                "next": str((nodes.get(leaves[i + 1]) or {}).get("title") or "-") if i + 1 < len(leaves) else "-",
                "text": text,
            }
        )
    return samples


_STEM = 6  # content words compared by their first letters: inflection (Czech) and plural/-ing forms
_TITLE_WORD_RE = re.compile(r"\w+")


# Words of four letters or more that say nothing about a topic (English and Czech).
_TITLE_STOPWORDS = frozenset(
    "about after also among based before between beyond from into over that their them these they this those through "
    "toward towards under using what when where which while with within without your "
    "jako nebo mezi podle které který která kteří jejich jeho této tento tato proti před přes skrz když také"
    .split()
)


def _title_words(title: str) -> set[str]:
    """A title's content words (four letters or more, not numbers, not in
    `_TITLE_STOPWORDS`), cut to their first `_STEM` letters (an apostrophe
    splits a word: a possessive's `s` falls away)."""
    return {
        w[:_STEM] for w in _TITLE_WORD_RE.findall(_norm_title(title))
        if len(w) >= 4 and not w.isdigit() and w not in _TITLE_STOPWORDS
    }


def _pair_sections(a: list[dict[str, Any]], b: list[dict[str, Any]]) -> tuple[list[tuple[dict, dict]], dict[str, Any]]:
    """Section pairs of the same topic, one to one: the same key and title
    (one outline, as the Czech benchmark book has), else the same title under
    another key (only a title that occurs once on each side: two "Summary"
    leaves of different chapters are not one topic; an empty title never
    pairs), else titles sharing at least two content words (greedily, the
    highest overlap first). Never by position: two outlines generated from a
    TXT spec differ, and a positional pair compares different topics. Returns
    the pairs and how they were found (`by`: per pair, in order), with the
    titles left without a counterpart (reported, never judged)."""
    pairs: list[tuple[dict, dict]] = []
    kinds: dict[int, str] = {}
    how = {"key": 0, "title": 0, "words": 0}
    left_a, left_b = list(a), list(b)

    def take(x: dict, y: dict, kind: str) -> None:
        pairs.append((x, y))
        kinds[id(x)] = kind
        how[kind] += 1
        left_a.remove(x)
        left_b.remove(y)

    by_key = {s["key"]: s for s in b}
    for s in a:
        other = by_key.get(s["key"])
        if other is not None and _norm_title(other["title"]) == _norm_title(s["title"]):
            take(s, other, "key")
    titles_a = Counter(_norm_title(s["title"]) for s in left_a)
    titles_b = Counter(_norm_title(s["title"]) for s in left_b)
    for s in list(left_a):
        title = _norm_title(s["title"])
        if not title or titles_a[title] != 1 or titles_b[title] != 1:
            continue
        take(s, next(o for o in left_b if _norm_title(o["title"]) == title), "title")
    # A title that repeats on its side is no topic in the word pass either.
    repeated_a = {t for t, n in Counter(_norm_title(s["title"]) for s in left_a).items() if n > 1}
    repeated_b = {t for t, n in Counter(_norm_title(s["title"]) for s in left_b).items() if n > 1}
    candidates = []
    for s in (x for x in left_a if _norm_title(x["title"]) not in repeated_a):
        for o in (y for y in left_b if _norm_title(y["title"]) not in repeated_b):
            x, y = _title_words(s["title"]), _title_words(o["title"])
            shared = len(x & y)
            if shared >= 2:
                candidates.append((shared / len(x | y), shared, s["key"], o["key"], s, o))
    for _score, _shared, _ka, _kb, s, o in sorted(candidates, key=lambda c: (-c[0], -c[1], c[2], c[3])):
        if s in left_a and o in left_b:
            take(s, o, "words")
    order = {s["key"]: i for i, s in enumerate(a)}
    pairs.sort(key=lambda p: order[p[0]["key"]])
    return pairs, {
        "paired_by": how, "by": [kinds[id(x)] for x, _y in pairs],
        "unmatched_a": [s["title"] for s in left_a], "unmatched_b": [s["title"] for s in left_b],
    }


def wilson(p: float, n: int, z: float = 1.96) -> tuple[float, float]:
    if n == 0:
        return (0.0, 1.0)
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return (round(max(0.0, centre - half), 3), round(min(1.0, centre + half), 3))


def _judge_client() -> Any:
    import openai

    base_url = os.environ.get("AUTOGENBOOK_LLM_BASE_URL") or os.environ.get("OPENROUTER_BASE_URL") or "https://openrouter.ai/api/v1"
    api_key = os.environ.get("OPENROUTER_API_KEY") or os.environ.get("AUTOGENBOOK_LLM_API_KEY") or "local"
    return openai.OpenAI(base_url=base_url, api_key=api_key, timeout=900.0)


def _ask_json(client: Any, model: str, prompt: str) -> dict[str, Any]:
    """One judge call; a failure or a reply without a JSON object is retried twice, then `{}`."""
    for attempt in range(3):
        try:
            resp = client.chat.completions.create(
                model=model, messages=[{"role": "user", "content": prompt}],
                response_format={"type": "json_object"},
            )
        except Exception as exc:  # noqa: BLE001 - the bench keeps going; the verdict counts as a tie
            print(f"[bench] judge call failed ({type(exc).__name__}: {str(exc)[:120]})", file=sys.stderr, flush=True)
            time.sleep(10 * (attempt + 1))
            continue
        text = resp.choices[0].message.content or ""
        match = re.search(r"\{.*\}", text, re.DOTALL)
        try:
            verdict = json.loads(match.group(0)) if match else None
        except ValueError:
            verdict = None
        if isinstance(verdict, dict):
            return verdict
    return {}


# The most of one section the judge reads (characters). The judges' contexts (128k tokens and more)
# hold two whole sections and the prompt: the longest section of the December books was about
# 19,000 characters, so nothing is cut at this limit; a longer one is cut, and the result counts it.
JUDGE_MAX_CHARS = 60_000


def _judged(text: str, limit: int) -> tuple[str, bool]:
    """`text` as the judge reads it, and whether it was cut to `limit`."""
    return (text, False) if len(text) <= limit else (text[:limit], True)


def judge(old: RunRecord, new: RunRecord, *, samples: int, model: str, seed: int = 7,
          max_chars: int = JUDGE_MAX_CHARS) -> dict[str, Any]:
    """Blind pairwise judgement, both orders per section pair. `old` is the
    baseline (in a model sweep: the first model), `new` the candidate. Only
    sections of the same topic are paired (`_pair_sections`); the others are
    reported, not judged. Each text is read whole up to `max_chars`."""
    client = _judge_client()
    graph = json.loads((Path(new.work_dir) / "out" / "structure_graph.json").read_text(encoding="utf-8"))
    book = (graph.get("nodes") or {}).get("book") or {}
    readers = (graph.get("graph") or {}).get("target_readers") or "-"
    found, pairing = _pair_sections(_section_samples(old), _section_samples(new))
    pairs = [(x, y, by) for (x, y), by in zip(found, pairing["by"])]
    random.Random(seed).shuffle(pairs)
    pairs = pairs[:samples]
    wins = ties = losses = failed = cut = 0
    criteria: dict[str, dict[str, int]] = {}
    for old_s, new_s, _by in pairs:
        old_text, old_cut = _judged(old_s["text"], max_chars)
        new_text, new_cut = _judged(new_s["text"], max_chars)
        cut += old_cut + new_cut
        for order in ("new_first", "old_first"):
            a, b = (new_text, old_text) if order == "new_first" else (old_text, new_text)
            prompt = JUDGE_PROMPT.format(
                book_title=book.get("title", "-"), readers=readers, title=new_s["title"],
                summary=new_s["summary"][:1500], prev_title=new_s["prev"], next_title=new_s["next"],
                a=a, b=b, schema=json.dumps(JUDGE_SCHEMA),
            )
            verdict = _ask_json(client, model, prompt)
            if not verdict:  # no answer is not a tie: counted apart, out of the win rate
                failed += 1
                continue

            def who(value: Any) -> str:
                if value == "tie" or value not in {"A", "B"}:
                    return "tie"
                return "new" if (value == "A") == (order == "new_first") else "old"

            overall = who(verdict.get("winner"))
            wins += overall == "new"
            losses += overall == "old"
            ties += overall == "tie"
            for crit in CRITERIA:
                bucket = criteria.setdefault(crit, {"new": 0, "old": 0, "tie": 0})
                bucket[who(verdict.get(crit))] += 1
    n = wins + losses + ties
    rate = (wins + 0.5 * ties) / n if n else None
    return {
        "judge_model": model,
        "old_label": old.label,
        "new_label": new.label,
        "pairs": len(pairs),
        "judgements": n,
        "new_wins": wins,
        "old_wins": losses,
        "ties": ties,
        "failed": failed,
        "new_win_rate": round(rate, 3) if rate is not None else None,
        "new_win_rate_ci95": wilson(rate, n) if rate is not None else None,
        "criteria": criteria,
        "paired_by": pairing["paired_by"],
        "sampled": [{"old_key": x["key"], "new_key": y["key"], "by": by} for x, y, by in pairs],
        "unmatched_old": pairing["unmatched_a"],
        "unmatched_new": pairing["unmatched_b"],
        "texts_cut": cut,
        "max_chars": max_chars,
        "samples": samples,
    }


def language_audit(run: RunRecord, *, samples: int, model: str, language: str, seed: int = 7,
                   max_chars: int = JUDGE_MAX_CHARS) -> dict[str, Any]:
    """Language errors per 1,000 words and mean naturalness (1-5) over a
    sample of sections, one judge call per section (each read whole up to
    `max_chars`; the words counted are the words judged)."""
    client = _judge_client()
    sections = _section_samples(run)
    random.Random(seed).shuffle(sections)
    errors: dict[str, int] = {}
    words = 0
    naturalness: list[int] = []
    examples: list[str] = []
    cut = 0
    for s in sections[:samples]:
        text, was_cut = _judged(s["text"], max_chars)
        audit = _ask_json(client, model, LANGUAGE_PROMPT.format(language=language, text=text, schema=json.dumps(LANGUAGE_SCHEMA)))
        if not audit:
            continue
        cut += was_cut
        words += len(_WORD_RE.findall(text))
        errs = audit.get("errors")
        for err in errs if isinstance(errs, list) else []:
            if not isinstance(err, dict):
                continue
            kind = str(err.get("type") or "other")
            errors[kind] = errors.get(kind, 0) + 1
            if len(examples) < 6:
                examples.append(f"{kind}: {str(err.get('quote'))[:80]} -> {str(err.get('fix'))[:80]}")
        if isinstance(audit.get("naturalness"), (int, float)):
            naturalness.append(int(audit["naturalness"]))
    total = sum(errors.values())
    return {
        "judge_model": model,
        "label": run.label,
        "sections": len(naturalness),
        "words": words,
        "errors": total,
        "errors_per_1000_words": round(1000 * total / words, 2) if words else None,
        "by_type": errors,
        "naturalness_mean": round(sum(naturalness) / len(naturalness), 2) if naturalness else None,
        "examples": examples,
        "texts_cut": cut,
    }


# ------------------------------------------------------------------- report
def render_report(runs: list[RunRecord], judgements: list[dict[str, Any]], notes: list[str],
                  audits: list[dict[str, Any]] | None = None) -> str:
    lines = [f"# Engine benchmark ({datetime.now(timezone.utc).isoformat(timespec='seconds')})", ""]
    lines += [f"- {n}" for n in notes] + [""]
    lines += [
        "| run | exit | wall s | requests | prompt tok | completion tok | cost USD | errors | 429 | retries | JSON repairs | sections | sec/min |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for r in runs:
        u, q = r.usage, r.quality
        present = q.get("sections_present") or 0
        per_min = round(present / (r.wall_s / 60), 2) if r.wall_s and present else 0
        repairs = f"{u.get('json_repairs')} ({u.get('json_repair_rate')})" if u.get("json_repair_rate") is not None else "-"
        lines.append(
            f"| {r.label} | {r.exit_code} | {r.wall_s} | {u.get('requests')} | {u.get('prompt_tokens')} | "
            f"{u.get('completion_tokens')} | {u.get('cost_usd')} | {u.get('errors')} | {u.get('rate_limited')} | "
            f"{u.get('retries', '-')} | {repairs} | {present}/{q.get('leaves')} | {per_min} |"
        )
    lines += [
        "",
        "| run | length budget met¹ | mean abs dev | citations | resolved | unknown | dup. paragraphs | headings vs outline | wrong language |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for r in runs:
        q = r.quality
        lines.append(
            f"| {r.label} | {q.get('page_budget_in_range')} | {q.get('page_budget_mean_abs_dev')} | {q.get('citations')} | "
            f"{q.get('citation_resolution_rate')} | {q.get('unknown_citations')} | {q.get('duplicated_paragraph_rate')} | "
            f"{q.get('heading_structure_match')} | {q.get('wrong_language_sections')} |"
        )
    lines += ["", "¹ Books and papers: share of sections within ±25 % of `n_pages` x 40 typeset lines. "
              "Presentations: share of slides with at most 10 non-empty lines (the old engine's slide limit)."]
    for j in judgements:
        new, old = j.get("new_label", "new"), j.get("old_label", "old")
        lines += [
            "",
            f"## Blind pairwise judge: {new} vs {old} ({j['judge_model']}, both orders)",
            "",
            f"- pairs: {j['pairs']}, judgements: {j['judgements']}, without an answer: {j.get('failed', 0)}",
            *_pairing_lines(j, new, old),
            f"- {new} wins {j['new_wins']}, {old} wins {j['old_wins']}, ties {j['ties']}",
            f"- {new} win rate: {j['new_win_rate']} (95 % CI {j['new_win_rate_ci95']})",
            "",
            f"| criterion | {new} | {old} | tie |",
            "|---|---:|---:|---:|",
        ]
        for crit, b in j["criteria"].items():
            lines.append(f"| {crit} | {b['new']} | {b['old']} | {b['tie']} |")
    if audits:
        lines += ["", "## Language audit (one judge call per sampled section)", "",
                  "| run | judge | sections | words | errors | per 1,000 words | naturalness 1-5 | by type |",
                  "|---|---|---:|---:|---:|---:|---:|---|"]
        for a in audits:
            by_type = ", ".join(f"{k} {v}" for k, v in sorted(a["by_type"].items(), key=lambda kv: -kv[1]))
            lines.append(f"| {a['label']} | {a['judge_model']} | {a['sections']} | {a['words']} | {a['errors']} | "
                         f"{a['errors_per_1000_words']} | {a['naturalness_mean']} | {by_type or '-'} |")
        cut = sum(a.get("texts_cut") or 0 for a in audits)
        if cut:
            lines += ["", f"{cut} audited section(s) were cut at the judge's character limit (the words counted are those judged)."]
    return "\n".join(lines) + "\n"


def _pairing_lines(j: dict[str, Any], new: str, old: str) -> list[str]:
    """How a judgement's sections were paired, what had no counterpart, what was cut."""
    how = j.get("paired_by")
    if how is None:  # a judgement recorded before sections were paired by topic
        return []
    lines = [f"- paired by key and title {how['key']}, by title {how['title']}, by shared title words {how['words']}"]
    if j.get("samples") and j["pairs"] < j["samples"]:
        why = "the outlines share no more topics" if j.get("unmatched_old") or j.get("unmatched_new") else "the book has no more sections"
        lines.append(f"- only {j['pairs']} pair(s) of the {j['samples']} asked for: {why}")
    for label, titles in ((old, j.get("unmatched_old") or []), (new, j.get("unmatched_new") or [])):
        if titles:
            lines.append(f"- {label}: {len(titles)} section(s) without a counterpart, not judged: " + "; ".join(titles))
    if j.get("texts_cut"):
        lines.append(f"- {j['texts_cut']} text(s) longer than {j.get('max_chars')} characters, cut there")
    return lines


@contextlib.contextmanager
def fake_llm_server(enabled: bool) -> Iterator[Any]:
    if not enabled:
        yield None
        return
    sys.path.insert(0, str(REPO_ROOT / "tests" / "engine"))
    from fake_llm import FakeLLM  # type: ignore

    fake = FakeLLM()
    saved = {k: os.environ.get(k) for k in ("AUTOGENBOOK_LLM_BASE_URL", "AUTOGENBOOK_LLM_API_KEY", "OPENROUTER_API_KEY")}
    with fake.serve() as base_url:
        os.environ["AUTOGENBOOK_LLM_BASE_URL"] = base_url
        os.environ["AUTOGENBOOK_LLM_API_KEY"] = "fake"
        os.environ.pop("OPENROUTER_API_KEY", None)
        try:
            yield fake
        finally:
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v


def _levels(value: str | None) -> list[int | None]:
    if not value:
        return [None]
    return [int(v) for v in value.split(",") if v.strip()]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--engine", choices=sorted(ENTRYPOINTS), default="new")
    parser.add_argument("--compare", action="store_true", help="run old and new on the same input")
    parser.add_argument("--input", required=True, help="benchmark dir, e.g. input/bench/cs_book")
    parser.add_argument("--out", default=None)
    parser.add_argument("--concurrency", default=None, help="new engine: one level or a comma list (e.g. 1,4)")
    parser.add_argument("--sweep", default=None, help="new engine concurrency sweep, e.g. 1,2,4,8")
    parser.add_argument("--context-mode", choices=["parallel", "chained"], default=None)
    parser.add_argument("--format", choices=["markdown", "latex", "pdf"], default=None)
    parser.add_argument("--judge", action="store_true", help="blind pairwise judge (needs an old and a new run)")
    parser.add_argument("--judge-samples", type=int, default=12)
    parser.add_argument("--judge-max-chars", type=int, default=JUDGE_MAX_CHARS,
                        help="the most of one section the judge reads (characters); a longer one is cut and counted")
    parser.add_argument("--judge-model", default=None, help="judge model id or a comma list, of which each judgement uses the first that wrote neither text "
                             "(env AUTOGENBOOK_JUDGE_MODEL; default: the mini model)")
    parser.add_argument("--fake-llm", action="store_true", help="serve tests/engine/fake_llm.py for the new engine")
    parser.add_argument("--timeout", type=float, default=6 * 3600)
    parser.add_argument("--old-run", default=None, help="reuse an existing old-engine work dir instead of running it")
    parser.add_argument("--models", default=None,
                        help="new engine model sweep, e.g. gpt-oss-120b@low,glm-5.3,qwen3.8-flash-next@none (model@reasoning "
                             "effort; @default sends none); with --judge every model is judged against the first")
    parser.add_argument("--reuse", action="store_true", help="--models: keep a model's finished run from an earlier invocation")
    parser.add_argument("--language-audit", default=None, metavar="LANGUAGE",
                        help="count language errors per section with the judge model, e.g. Czech")
    parser.add_argument("extra", nargs="*", help="extra argv appended to every run (after --)")
    args = parser.parse_args(argv)
    if args.judge_max_chars <= 0:
        parser.error("--judge-max-chars must be positive")

    template = Path(args.input) if Path(args.input).is_absolute() else REPO_ROOT / args.input
    out_root = Path(args.out) if args.out else REPO_ROOT / "output" / "bench" / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out_root.mkdir(parents=True, exist_ok=True)
    notes = [f"input: `{template.relative_to(REPO_ROOT) if template.is_relative_to(REPO_ROOT) else template}`"]
    runs: list[RunRecord] = []
    engines = ["old", "new"] if args.compare else [args.engine]
    levels = _levels(args.sweep or args.concurrency)

    with fake_llm_server(args.fake_llm) as fake:
        if fake is not None:
            notes.append("**Fake-LLM smoke numbers** (tests/engine/fake_llm.py): timings, tokens and quality are not real.")
        model = args.models or os.environ.get("AUTOGENBOOK_LLM_MODEL") or "openai/gpt-5-mini (default)"
        notes.append(f"model: `{model}`; base URL: `{os.environ.get('AUTOGENBOOK_LLM_BASE_URL') or 'OpenRouter (default)'}`")
        effort = (os.environ.get("AUTOGENBOOK_LLM_REASONING_EFFORT") or "").strip()
        if effort:
            notes.append(f"reasoning effort: `{effort}` (sent by the new engine only; the old engine runs the model's default)")
        if args.models:
            for model_id, model_effort in parse_models(args.models):
                label = model_id + (f"@{model_effort or 'default'}" if model_effort is not None else "")
                work_dir = out_root / label.replace("/", "_")
                record = reuse_run(work_dir) if args.reuse else None
                if record is None:
                    record = run_one(
                        "new", template, work_dir,
                        concurrency=levels[0], context_mode=args.context_mode, output_format=args.format,
                        timeout_s=args.timeout, extra_args=list(args.extra), model=model_id, effort=model_effort, label=label,
                    )
                record.label = label
                runs.append(record)
        for engine in ([] if args.models else engines):
            if engine == "old" and args.old_run:
                old_dir = Path(args.old_run)
                runs.append(RunRecord("old", "old (reused)", str(old_dir), 0, 0.0,
                                      usage=collect_usage(old_dir / "out"), quality=quality_metrics(old_dir / "out")))
                continue
            for level in (levels if engine == "new" else [None]):
                label = f"{engine}" + (f"_c{level}" if level else "")
                before = len(fake.calls) if fake is not None else 0
                record = run_one(
                    engine, template, out_root / label,
                    concurrency=level, context_mode=args.context_mode, output_format=args.format,
                    timeout_s=args.timeout, extra_args=list(args.extra),
                )
                if fake is not None:
                    record.fake_llm_requests = len(fake.calls) - before
                runs.append(record)
        judgements: list[dict[str, Any]] = []
        judges = resolve_judge_model(args.judge_model, os.environ)
        def model_of(run: RunRecord) -> str:
            return run.model or run.label.split("@")[0]

        if args.judge:
            finished = [r for r in runs if r.exit_code == 0]
            if args.models:
                # Every model against the first (the baseline), by a judge that wrote neither.
                if finished and finished[0] is runs[0]:
                    for cand in finished[1:]:
                        judge_model = pick_judge(judges, {model_of(runs[0]), model_of(cand)})
                        judgements.append(judge(runs[0], cand, samples=args.judge_samples, model=judge_model,
                                                          max_chars=args.judge_max_chars))
                else:
                    notes.append("judge skipped: the baseline (first model) run failed")
            else:
                old_runs = [r for r in runs if r.engine in {"old", "fake"}]
                new_runs = [r for r in runs if r.engine == "new"]
                if not old_runs and args.fake_llm and new_runs:
                    # Smoke mode: judge the new run against itself so the judge path is exercised.
                    old_runs = new_runs[:1]
                    notes.append("judge ran new-vs-new (smoke): no old run available")
                if old_runs and new_runs:
                    judge_model = pick_judge(judges, set())
                    judgements.append(judge(old_runs[0], new_runs[-1], samples=args.judge_samples, model=judge_model,
                                                 max_chars=args.judge_max_chars))
                else:
                    notes.append("judge skipped: needs one old and one new run")
        audits: list[dict[str, Any]] = []
        if args.language_audit:
            for r in runs:
                if r.exit_code == 0:
                    audits.append(language_audit(r, samples=args.judge_samples, language=args.language_audit,
                                                 model=pick_judge(judges, {model_of(r)}), max_chars=args.judge_max_chars))

    if args.sweep:
        notes.append("concurrency sweep: sections/min and error/429 counts per level are in the first table")
    report = render_report(runs, judgements, notes, audits)
    (out_root / "report.md").write_text(report, encoding="utf-8")
    (out_root / "report.json").write_text(
        json.dumps({"runs": [r.__dict__ for r in runs], "judgements": judgements, "language_audit": audits, "notes": notes}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(report)
    print(f"[bench] report written to {out_root}", file=sys.stderr)
    return 0 if all(r.exit_code == 0 for r in runs) else 1


if __name__ == "__main__":
    raise SystemExit(main())
