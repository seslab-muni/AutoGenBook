"""Polish benchmark: what the typography layer and the LLM copy-edit pass
(`engine.polish`, issue #200) catch on a fixed sample, and what they break.

Input: `input/bench/polish/` - writer-model sections (`<lang>_<topic>.md`) and
`gold.json`, hand-annotated errors per section (`{"text": <exact erroneous
span>, "kind": grammar|spelling|punctuation|typography|wording|terminology}`).

For every copy-editor configuration given with `--models` (one model, or a
comma list whose validated edits are united, exactly as the pipeline does):

- typography findings per 1,000 words before and after the deterministic
  layer (`engine.polish.typography.findings`);
- edits applied / rejected by the validator, per reason;
- gold recall: the share of gold errors an applied change touches (typography
  gold counts as caught when the deterministic layer changed it), overall and
  for the LLM's share (gold without typography);
- with `--judge MODEL`: every applied edit labelled by a judge model
  (fix / improve / neutral / wrong / meaning), giving the good-edit rate and
  the harmful-edit rate (wrong + meaning) - the numbers that decide whether a
  configuration may apply its edits without review;
- tokens and wall-clock seconds per 1,000 words.

Usage (from the repo root; LLM settings from the usual environment):

    python scripts/bench_polish.py --models gemma4 gemma4,glm-5.3 --effort glm-5.3=low --judge kimi-k3.1-pro
    python scripts/bench_polish.py --models fake --fake-llm        # harness smoke test, no key

Writes `report.md` and `report.json` under `--out` (default
`output/bench/polish-<timestamp>/`). Local only, never in CI.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import re
import sys
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from pydantic import BaseModel  # noqa: E402

from engine.assemble.citations import CitationIndex  # noqa: E402
from engine.config import llm_settings_from_env  # noqa: E402
from engine.events import MemorySink  # noqa: E402
from engine.llm.client import LLMClient  # noqa: E402
from engine.llm.usage import UsageLedger  # noqa: E402
from engine.polish.copyedit import copyedit  # noqa: E402
from engine.polish.edits import RejectedEdit  # noqa: E402
from engine.pipeline.text import repair_citation_markers  # noqa: E402
from engine.polish.typography import findings, normalize  # noqa: E402

CORPUS = REPO_ROOT / "input" / "bench" / "polish"
LABELS = ("fix", "improve", "neutral", "wrong", "meaning")
_WORD_RE = re.compile(r"\w+")


class JudgedEdit(BaseModel):
    id: int
    label: str
    why: str = ""


class Judgement(BaseModel):
    labels: list[JudgedEdit]


JUDGE_SYSTEM = """You are a senior {language} language editor auditing another editor's corrections to a university textbook.
For each numbered edit decide one label:
- "fix": the original contains a real error (grammar, spelling, punctuation, unidiomatic word or term) and the edit corrects it;
- "improve": the original is acceptable but the edit makes it clearly more natural or precise, meaning unchanged;
- "neutral": a matter of taste;
- "wrong": the edit introduces an error or makes the text worse;
- "meaning": the edit changes the meaning or a fact.
Judge each edit independently against the text. Return JSON {{"labels": [{{"id": <n>, "label": "...", "why": "<max 12 words>"}}]}}."""


@dataclass
class SectionResult:
    name: str
    words: int
    typography_before: int
    typography_after: int
    applied: list[dict[str, Any]]
    rejected: list[RejectedEdit]
    failed_chunks: int
    gold: int = 0
    gold_hit: int = 0
    gold_llm: int = 0
    gold_llm_hit: int = 0
    labels: Counter = field(default_factory=Counter)


def _index_of(text: str) -> CitationIndex:
    """The KB keys the text cites, as a citation index (what `clean_body` has)."""
    keys = sorted(set(re.findall(r"kb_[A-Za-z0-9_.:-]+[A-Za-z0-9]", text)))
    return CitationIndex.from_kb_sources({"chunks": [{"cite_key": k, "rid": f"RID:kb:x_00000000:chunk:{i}"} for i, k in enumerate(keys)]})


def _words(text: str) -> int:
    return len(_WORD_RE.findall(text))


def _gold_hits(language: str, normalized: str, applied: list[dict[str, Any]], gold: list[dict[str, str]]) -> tuple[int, int, int, int]:
    """Gold errors caught: typography ones when the deterministic layer changed
    them, the others when an applied edit overlaps them."""
    total = hit = llm_total = llm_hit = 0
    for item in gold:
        total += 1
        needle = item["text"]
        if item["kind"] == "typography":
            hit += int(needle not in normalized)
            continue
        llm_total += 1
        target = normalize(needle, language)
        at = normalized.find(target)
        if at < 0:
            at = normalized.find(needle)
            target = needle
        touched = at >= 0 and any(h["start"] < at + len(target) and at < h["end"] for h in applied)
        hit += int(touched)
        llm_hit += int(touched)
    return total, hit, llm_total, llm_hit


async def _judge(llm: LLMClient, model: str, language: str, text: str, applied: list[dict[str, Any]]) -> Counter:
    if not applied:
        return Counter()
    lines = [f'Edit {i}: "{h["removed"]}" -> "{h["added"]}"' for i, h in enumerate(applied, 1)]
    messages = [
        {"role": "system", "content": JUDGE_SYSTEM.format(language="Czech" if language == "cs" else "English")},
        {"role": "user", "content": f"Text:\n{text}\n\nEdits:\n" + "\n".join(lines)},
    ]
    result = await llm.structured(messages, Judgement, label="bench.polish.judge", model=model, max_tokens=12000, reasoning_effort="low")
    labels = Counter()
    for item in result.labels:
        labels[item.label if item.label in LABELS else "neutral"] += 1
    labels["unjudged"] += max(0, len(applied) - sum(labels.values()))
    return labels


async def run_config(
    llm: LLMClient, ledger: UsageLedger, models: tuple[str, ...], efforts: dict[str, str], gold: dict[str, list[dict[str, str]]],
    judge: str | None, max_tokens: int, files: list[Path],
) -> dict[str, Any]:
    effort = next((efforts[m] for m in models if m in efforts), None)
    tokens_before = ledger.totals()["total_tokens"]
    started = time.perf_counter()
    sections: list[SectionResult] = []
    for path in files:
        language = path.stem.split("_")[0]
        original = path.read_text(encoding="utf-8")
        normalized = normalize(repair_citation_markers(original, _index_of(original)), language)
        outcome = await copyedit(normalized, language=language, llm=llm, models=models, reasoning_effort=effort, max_tokens=max_tokens)
        applied = outcome.report()["applied"]
        result = SectionResult(
            path.name, _words(original), sum(findings(original, language).values()), sum(findings(outcome.text, language).values()),
            applied, outcome.plan.rejected, len(outcome.failed_chunks),
        )
        if path.name in gold:
            result.gold, result.gold_hit, result.gold_llm, result.gold_llm_hit = _gold_hits(language, normalized, applied, gold[path.name])
        sections.append(result)
    elapsed = time.perf_counter() - started
    tokens = ledger.totals()["total_tokens"] - tokens_before
    if judge:
        for path, result in zip(files, sections):
            raw = path.read_text(encoding="utf-8")
            text = normalize(repair_citation_markers(raw, _index_of(raw)), path.stem.split("_")[0])
            result.labels = await _judge(llm, judge, path.stem.split("_")[0], text, result.applied)
    words = sum(s.words for s in sections) or 1
    applied = sum(len(s.applied) for s in sections)
    labels = sum((s.labels for s in sections), Counter())
    judged = sum(labels[label] for label in LABELS)
    return {
        "models": list(models),
        "reasoning_effort": effort,
        "sections": len(sections),
        "words": words,
        "typography_per_1k_before": round(1000 * sum(s.typography_before for s in sections) / words, 2),
        "typography_per_1k_after": round(1000 * sum(s.typography_after for s in sections) / words, 2),
        "applied": applied,
        "applied_per_1k_words": round(1000 * applied / words, 2),
        "rejected": dict(Counter(r.reason for s in sections for r in s.rejected)),
        "failed_chunks": sum(s.failed_chunks for s in sections),
        "gold": sum(s.gold for s in sections),
        "gold_recall": round(sum(s.gold_hit for s in sections) / max(1, sum(s.gold for s in sections)), 3),
        "gold_llm": sum(s.gold_llm for s in sections),
        "gold_llm_recall": round(sum(s.gold_llm_hit for s in sections) / max(1, sum(s.gold_llm for s in sections)), 3),
        "labels": dict(labels),
        "good_rate": round((labels["fix"] + labels["improve"]) / judged, 3) if judged else None,
        "harmful_rate": round((labels["wrong"] + labels["meaning"]) / judged, 3) if judged else None,
        "tokens_per_1k_words": round(1000 * tokens / words),
        "seconds_per_1k_words": round(1000 * elapsed / words, 1),
        "per_section": [
            {"name": s.name, "applied": len(s.applied), "rejected": len(s.rejected), "gold": s.gold, "gold_hit": s.gold_hit,
             "labels": dict(s.labels), "edits": [{"removed": h["removed"], "added": h["added"], "kind": h["kind"]} for h in s.applied]}
            for s in sections
        ],
    }


def render(results: list[dict[str, Any]], judge: str | None) -> str:
    lines = [
        "# Polish benchmark", "",
        f"Judge: {judge or '(none: run with --judge MODEL for good/harmful rates)'}", "",
        "| models | effort | applied / 1k words | good | harmful | gold recall | gold recall (LLM share) | rejected | failed chunks | typography / 1k before -> after | tokens / 1k words | s / 1k words |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for r in results:
        rejected = ", ".join(f"{k} {v}" for k, v in sorted(r["rejected"].items())) or "-"
        pct = lambda v: "-" if v is None else f"{100 * v:.0f}%"  # noqa: E731
        lines.append(
            f"| {', '.join(r['models'])} | {r['reasoning_effort'] or '-'} | {r['applied_per_1k_words']} | {pct(r['good_rate'])} | "
            f"{pct(r['harmful_rate'])} | {pct(r['gold_recall'])} of {r['gold']} | {pct(r['gold_llm_recall'])} of {r['gold_llm']} | "
            f"{rejected} | {r['failed_chunks']} | {r['typography_per_1k_before']} -> {r['typography_per_1k_after']} | "
            f"{r['tokens_per_1k_words']} | {r['seconds_per_1k_words']} |"
        )
    return "\n".join(lines) + "\n"


@contextlib.contextmanager
def _fake_llm(enabled: bool):
    if not enabled:
        yield None
        return
    sys.path.insert(0, str(REPO_ROOT / "tests" / "engine"))
    from fake_llm import FakeLLM  # noqa: PLC0415

    yield FakeLLM().transport()


async def amain(args: argparse.Namespace) -> int:
    files = sorted(p for p in CORPUS.glob("*.md") if not args.only or any(o in p.name for o in args.only))
    gold = json.loads((CORPUS / "gold.json").read_text(encoding="utf-8"))
    efforts = dict(item.split("=", 1) for item in args.effort)
    out = Path(args.out or REPO_ROOT / "output" / "bench" / f"polish-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}")
    out.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    if args.fake_llm:
        env.update(AUTOGENBOOK_LLM_BASE_URL="http://fake.local/v1", AUTOGENBOOK_LLM_API_KEY="fake")
    ledger = UsageLedger(None)
    with _fake_llm(args.fake_llm) as transport:
        llm = LLMClient(llm_settings_from_env(env), ledger=ledger, sink=MemorySink(), concurrency=args.concurrency, transport=transport)
        try:
            results = []
            for spec in args.models:
                models = tuple(m.strip() for m in spec.split(",") if m.strip())
                print(f"[polish bench] {', '.join(models)} ...", flush=True)
                results.append(await run_config(llm, ledger, models, efforts, gold, args.judge, args.max_tokens, files))
        finally:
            await llm.aclose()
    (out / "report.json").write_text(json.dumps({"judge": args.judge, "results": results}, ensure_ascii=False, indent=1), encoding="utf-8")
    (out / "report.md").write_text(render(results, args.judge), encoding="utf-8")
    print(render(results, args.judge))
    print(f"[polish bench] report: {out}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--models", nargs="+", required=True, help="one configuration per argument; a comma list is a union")
    parser.add_argument("--effort", nargs="*", default=[], help="MODEL=EFFORT reasoning effort per model, e.g. glm-5.3=low")
    parser.add_argument("--judge", default=None, help="judge model for good/harmful rates (pick another family than the editors)")
    parser.add_argument("--only", nargs="*", default=[], help="substrings of the section files to run (e.g. cs_)")
    parser.add_argument("--max-tokens", type=int, default=6000)
    parser.add_argument("--concurrency", type=int, default=2, help="parallel requests (the e-INFRA key allows ~4 in total)")
    parser.add_argument("--fake-llm", action="store_true", help="smoke-test the harness against the fake LLM")
    parser.add_argument("--out", default=None)
    return asyncio.run(amain(parser.parse_args(argv)))


if __name__ == "__main__":
    raise SystemExit(main())
