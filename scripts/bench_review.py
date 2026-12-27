"""Review-loop benchmark (issue #249): does the review/revise loop make a
section better, and does a change to the loop make it better than before?

An independent judge model compares two versions of the same section blind:
it sees the section's brief, the excerpts its author had, and the two texts
as "Text 1" and "Text 2" in a random (seeded) order, and says for each
criterion which text is better or that they are equal - grounding in the
excerpts, coverage of the brief, structure and coherence, redundancy,
language - then overall; it also counts the claims in each text that the
excerpts do not support. Results are win/loss/tie counts over all sections
with a two-sided sign test, never single anecdotes.

The texts come from the version log a book run keeps
(`out/.kb_cache/engine/versions/<key>.json`, `engine.pipeline.state.VersionLog`):
each leaf's draft and the text after each revision round, with the review of
each. Commands:

    replay --from RUN_OUT --to NEW_OUT
        Prepare NEW_OUT so that `python -m engine ... -o NEW_OUT --resume`
        runs the loop again from exactly the base run's drafts: the
        structure, glossary and knowledge-base caches are copied, every
        leaf's saved draft becomes its finished draft stage, sections and
        reviews are left out. Two variants then differ only in what the loop
        does (run the engine with the variant's options/environment, but the
        base run's spec and --context-mode: both are part of a draft's
        fingerprint, and the engine writes new drafts for another one; the
        judge report says how many leaves of a pair share their draft).

    judge --pair NAME=RUN_A:LABEL_A,RUN_B:LABEL_B [...]
        Labels: draft, round1, round2, ..., last (the last revision round's
        text, the draft when the leaf was not revised) and final (the section
        file, after length and polish). A leaf both sides have is judged once
        per pair; identical texts count as a tie without a call.

    cost RUN_OUT [...]
        Per run: chat requests and tokens by role, wall time, revision rounds
        per leaf and review issue counts per round.

    outcomes RUN_OUT [...]
        Per run, what the loop achieved and what it cost (issue #398, D7): the
        verifier's verdict on every issue a revision round addressed, per round
        (fixed, open, citation_removed), the serious issues each leaf's last
        review still lists, the citations the final check left flagged and the
        sentences left uncited, the loop's own tokens (without consistency
        patches) and request time (reviewer, reviser, verifier, citation check;
        comparable between a base run and its replay, which skips drafting), the
        targeted rounds that fell back to a whole rewrite, and how much each kept
        round changed (word-level hunks, the share of words touched: what "what
        the review changed" has to show).

Usage (from the repo root; LLM settings from the usual environment):

    python scripts/bench_review.py judge --judge kimi-k3.1-pro \\
        --pair "r1-vs-draft=runs/cs:draft,runs/cs:round1" "r2-vs-r1=runs/cs:round1,runs/cs:round2"
    python scripts/bench_review.py judge --fake-llm --pair ...     # harness smoke test, no key

Writes `report.md` and `report.json` under `--out` (default
`output/bench/review-<timestamp>/`). Local only, never in CI.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import difflib
import hashlib
import json
import math
import os
import random
import shutil
import statistics
import sys
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Literal

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from pydantic import BaseModel, Field, field_validator  # noqa: E402

from engine.config import llm_settings_from_env  # noqa: E402
from engine.events import MemorySink  # noqa: E402
from engine.graph.doc_graph import DocGraph  # noqa: E402
from engine.llm.client import LLMClient  # noqa: E402
from engine.llm.usage import UsageLedger  # noqa: E402
from engine.spec.language import language_name  # noqa: E402

CRITERIA = ("grounding", "coverage", "structure", "redundancy", "language", "overall")
VERSIONS = Path(".kb_cache") / "engine" / "versions"
WORK = Path(".kb_cache") / "engine" / "work"
MAX_CONTEXT_CHARS = 24000


# ---------------------------------------------------------------- the judge
class PairVerdict(BaseModel):
    unsupported_1: int = Field(description="How many factual claims of Text 1 the excerpts do not support")
    unsupported_2: int = Field(description="How many factual claims of Text 2 the excerpts do not support")
    grounding: Literal["1", "2", "tie"] = Field(description="1, 2 or tie")
    coverage: Literal["1", "2", "tie"] = Field(description="1, 2 or tie")
    structure: Literal["1", "2", "tie"] = Field(description="1, 2 or tie")
    redundancy: Literal["1", "2", "tie"] = Field(description="1, 2 or tie")
    language: Literal["1", "2", "tie"] = Field(description="1, 2 or tie")
    overall: Literal["1", "2", "tie"] = Field(description="1, 2 or tie")
    reason: str = Field("", description="One or two sentences: what decided the overall verdict")

    @field_validator(*CRITERIA, mode="before")
    @classmethod
    def _choice(cls, value: Any) -> Any:
        """`Text 1`, ` 2 `, `TIE` are read as meant; anything else fails
        validation (the client asks again) instead of counting as a tie."""
        text = str(value if value is not None else "").strip().lower().removeprefix("text").strip()
        return text if text in {"1", "2", "tie"} else value

    @field_validator("unsupported_1", "unsupported_2", mode="before")
    @classmethod
    def _count(cls, value: Any) -> int:
        try:
            return max(0, int(value))
        except (TypeError, ValueError):
            return 0


JUDGE_SYSTEM = """You are a senior academic editor judging two versions of the same section of a {language} university textbook.
Both were written from the same brief and the same source excerpts. Compare them on each criterion and answer "1", "2" or "tie"
(tie only when you see no real difference on that criterion):

- grounding: factual claims, numbers and definitions are supported by the excerpts, and citations point to excerpts that support them;
- coverage: everything the brief asks for is covered, nothing off-brief is added;
- structure: the section has a clear thread - paragraphs follow from each other, transitions work, nothing is orphaned or out of order;
- redundancy: the section does not repeat itself (the same statement or definition twice, restated summaries); fewer repetitions wins;
- language: correct {language} (grammar, word choice, register for the readers), the whole text in {language};
- overall: which version a careful editor would rather publish.

Also count, for each text, the factual claims the excerpts do not support (general knowledge any reader shares does not count).
Judge content, not length: a longer text is not better for being longer. The order of the texts means nothing."""

JUDGE_USER = """Section: {title}
Brief: {summary}
Target length: about {target_words} words

Source excerpts the author had:
<<<
{context}
>>>

Text 1:
<<<
{text_1}
>>>

Text 2:
<<<
{text_2}
>>>"""


# ------------------------------------------------------------------- inputs
@dataclass
class Leaf:
    key: str
    title: str
    summary: str
    target_words: int
    language: str
    texts: dict[str, str]
    reviews: dict[str, dict[str, Any]]
    contexts: dict[str, str]  # label -> the excerpts that text's author had
    draft_body: str = ""


def _target_words(n_pages: float) -> int:
    from engine.pipeline.text import lines_to_words, target_lines  # noqa: PLC0415

    return lines_to_words(target_lines(n_pages))


def load_run(out: Path) -> dict[str, Leaf]:
    """Every leaf of `out` that has a version log."""
    graph = DocGraph.load(out / "structure_graph.json")
    language = str(graph.attrs.get("language") or "en")
    leaves: dict[str, Leaf] = {}
    for key in graph.leaves():
        path = out / VERSIONS / f"{key}.json"
        if not path.is_file():
            continue
        data = json.loads(path.read_text(encoding="utf-8"))
        entries = data.get("texts") or {}
        texts = {label: str(entry.get("body") or "") for label, entry in entries.items() if entry.get("body")}
        reviews = {label: entry["review"] for label, entry in entries.items() if isinstance(entry.get("review"), dict)}
        # Per text: its own excerpts; logs of the first harness version kept only the last round's.
        fallback = str(data.get("context") or (data.get("draft") or {}).get("context") or "")
        contexts = {label: str(entry.get("context") or fallback) for label, entry in entries.items()}
        contexts["draft"] = str((data.get("draft") or {}).get("context") or contexts.get("draft") or fallback)
        # The rounds the loop kept (an undone one, issue #319, never became the section's text).
        rounds = sorted(
            (label for label in texts if label.startswith("round") and entries[label].get("kept") is not False),
            key=lambda s: int(s[5:] or 0),
        )
        last = rounds[-1] if rounds else "draft"
        texts["last"], contexts["last"] = texts.get(last, ""), contexts.get(last, fallback)
        contexts["final"] = contexts["last"]
        section = out / "sections" / f"{key}.md"
        if section.is_file():
            texts["final"] = section.read_text(encoding="utf-8")
        node = graph.nodes[key]
        leaves[key] = Leaf(
            key=key, title=str(node.get("title") or ""), summary=str(node.get("summary") or ""),
            target_words=_target_words(float(node.get("n_pages") or 1.0)), language=language, texts=texts, reviews=reviews,
            contexts=contexts, draft_body=str((data.get("draft") or {}).get("body") or ""),
        )
    return leaves


def _blocks(context: str) -> list[str]:
    if not context or context == "(none)":
        return []
    return [b if b.startswith("[") else "[" + b for b in context.split("\n\n[") if b.strip()]


def _union_context(a: str, b: str) -> str:
    """Both texts' excerpts, alternating between the two lists so that a cut
    at `MAX_CONTEXT_CHARS` favours neither side; duplicates once."""
    seen: set[str] = set()
    merged: list[str] = []
    size = 0
    left, right = _blocks(a), _blocks(b)
    for i in range(max(len(left), len(right))):
        for block in (left[i:i + 1] + right[i:i + 1]):
            head = block[:200]
            if head in seen:
                continue
            if size + len(block) + 2 > MAX_CONTEXT_CHARS:
                return "\n\n".join(merged) + "\n\n[...]"
            seen.add(head)
            merged.append(block)
            size += len(block) + 2
    return "\n\n".join(merged)


# -------------------------------------------------------------------- judge
@dataclass
class Side:
    run: Path
    label: str

    @classmethod
    def parse(cls, text: str) -> "Side":
        run, _, label = text.rpartition(":")
        if not run or not label:
            raise SystemExit(f"bad side '{text}': expected RUN_OUT:LABEL")
        return cls(Path(run).expanduser(), label)


@dataclass
class PairSpec:
    name: str
    a: Side
    b: Side

    @classmethod
    def parse(cls, text: str) -> "PairSpec":
        name, _, sides = text.partition("=")
        a, _, b = sides.partition(",")
        if not (name and a and b):
            raise SystemExit(f"bad pair '{text}': expected NAME=RUN_A:LABEL_A,RUN_B:LABEL_B")
        return cls(name, Side.parse(a), Side.parse(b))


@dataclass
class Judged:
    key: str
    verdict: dict[str, str]  # criterion -> "A" | "B" | "tie"
    unsupported_a: int
    unsupported_b: int
    words_a: int
    words_b: int
    similarity: float
    reason: str = ""
    called: bool = True
    flipped: bool = False  # B was shown as Text 1


@dataclass
class PairResult:
    spec: PairSpec
    judged: list[Judged] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)
    seconds: float = 0.0
    tokens: int = 0
    same_draft: int = 0


def sign_test(wins: int, losses: int) -> float:
    """Two-sided exact sign test p-value over the non-tied comparisons."""
    n = wins + losses
    if n == 0:
        return 1.0
    k = min(wins, losses)
    tail = sum(math.comb(n, i) for i in range(k + 1)) / 2**n
    return min(1.0, 2 * tail)


async def judge_leaf(
    llm: LLMClient, model: str, effort: str | None, leaf_a: Leaf, leaf_b: Leaf, label_a: str, label_b: str, flip: bool,
) -> Judged:
    """One blind judgement; `flip` shows B as Text 1."""
    text_a, text_b = leaf_a.texts[label_a], leaf_b.texts[label_b]
    words_a, words_b = len(text_a.split()), len(text_b.split())
    similarity = round(SequenceMatcher(None, text_a, text_b, autojunk=False).ratio(), 3)
    if text_a == text_b:
        return Judged(leaf_a.key, {c: "tie" for c in CRITERIA}, 0, 0, words_a, words_b, similarity, "identical", called=False)
    first, second = (text_b, text_a) if flip else (text_a, text_b)
    language = language_name(leaf_a.language)
    messages = [
        {"role": "system", "content": JUDGE_SYSTEM.format(language=language)},
        {"role": "user", "content": JUDGE_USER.format(
            title=leaf_a.title, summary=leaf_a.summary or "(none)", target_words=leaf_a.target_words,
            context=_union_context(leaf_a.contexts.get(label_a, ""), leaf_b.contexts.get(label_b, "")) or "(none)", text_1=first, text_2=second,
        )},
    ]
    out = await llm.structured(
        messages, PairVerdict, label="bench.review.judge", model=model, max_tokens=16000, reasoning_effort=effort, node_key=leaf_a.key,
    )
    to_side = {"1": "B" if flip else "A", "2": "A" if flip else "B", "tie": "tie"}
    verdict = {c: to_side[getattr(out, c)] for c in CRITERIA}
    unsupported_a, unsupported_b = (out.unsupported_2, out.unsupported_1) if flip else (out.unsupported_1, out.unsupported_2)
    return Judged(leaf_a.key, verdict, unsupported_a, unsupported_b, words_a, words_b, similarity, out.reason[:300], flipped=flip)


async def judge_pair(
    llm: LLMClient, ledger: UsageLedger, spec: PairSpec, model: str, effort: str | None, seed: int, concurrency: int,
) -> PairResult:
    runs_a, runs_b = load_run(spec.a.run), load_run(spec.b.run)
    keys = [k for k in runs_a if k in runs_b and spec.a.label in runs_a[k].texts and spec.b.label in runs_b[k].texts]
    result = PairResult(spec)
    # Each leaf's order from its own seed: adding a leaf changes no other leaf's order.
    flips = {key: random.Random(f"{seed}:{spec.name}:{key}").random() < 0.5 for key in keys}
    # Cross-run pairs are only paired comparisons when both runs started from the same draft (`replay`).
    result.same_draft = sum(1 for k in keys if runs_a[k].draft_body and runs_a[k].draft_body == runs_b[k].draft_body)
    gate = asyncio.Semaphore(concurrency)
    tokens_before = ledger.totals()["total_tokens"]
    started = time.perf_counter()

    async def one(key: str) -> Judged | None:
        async with gate:
            try:
                return await judge_leaf(llm, model, effort, runs_a[key], runs_b[key], spec.a.label, spec.b.label, flips[key])
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - one failed judgement is reported, not fatal
                result.failed.append(f"{key}: {type(exc).__name__}: {str(exc)[:200]}")
                return None

    for judged in await asyncio.gather(*(one(k) for k in keys)):
        if judged is not None:
            result.judged.append(judged)
    result.judged.sort(key=lambda j: [int(p) if p.isdigit() else p for p in j.key.split("-")])
    result.seconds = round(time.perf_counter() - started, 1)
    result.tokens = ledger.totals()["total_tokens"] - tokens_before
    return result


def summarize(result: PairResult) -> dict[str, Any]:
    n = len(result.judged)
    criteria: dict[str, Any] = {}
    for criterion in CRITERIA:
        counts = Counter(j.verdict[criterion] for j in result.judged)
        a, b, tie = counts["A"], counts["B"], counts["tie"]
        criteria[criterion] = {
            "b_wins": b, "a_wins": a, "ties": tie, "n": n,
            "b_win_rate": round(b / (a + b), 3) if a + b else None, "p_sign": round(sign_test(b, a), 4),
        }
    mean = lambda values: round(sum(values) / len(values), 2) if values else None  # noqa: E731
    # Position bias: how often the overall winner was the text shown first.
    decided = [j for j in result.judged if j.called and j.verdict["overall"] != "tie"]
    first = sum(1 for j in decided if (j.verdict["overall"] == "B") == j.flipped)
    return {
        "name": result.spec.name,
        "a": f"{result.spec.a.run}:{result.spec.a.label}",
        "b": f"{result.spec.b.run}:{result.spec.b.label}",
        "n": n,
        "judge_calls": sum(j.called for j in result.judged),
        "same_draft": result.same_draft,
        "failed": result.failed,
        "criteria": criteria,
        "unsupported_mean_a": mean([j.unsupported_a for j in result.judged if j.called]),
        "unsupported_mean_b": mean([j.unsupported_b for j in result.judged if j.called]),
        "words_mean_a": mean([j.words_a for j in result.judged]),
        "words_mean_b": mean([j.words_b for j in result.judged]),
        "similarity_mean": mean([j.similarity for j in result.judged]),
        "overall_first_shown_wins": f"{first}/{len(decided)}",
        "seconds": result.seconds,
        "tokens": result.tokens,
        "leaves": [j.__dict__ for j in result.judged],
    }


def render_judge(summaries: list[dict[str, Any]], model: str, effort: str | None, seed: int) -> str:
    lines = [
        "# Review-loop benchmark: pairwise judgements", "",
        f"Judge: `{model}` (reasoning effort {effort or 'default'}), seed {seed}. Each row: how often B beat A,",
        "A beat B, or the judge saw no difference, over n sections; p = two-sided sign test over the decided ones,",
        "uncorrected for the number of criteria and pairs (read a single p near .05 as a hint, not a result).", "",
    ]
    for s in summaries:
        lines += [
            f"## {s['name']}", "", f"A = `{s['a']}`  ", f"B = `{s['b']}`", "",
            f"n = {s['n']} sections ({s['judge_calls']} judged, {s['n'] - s['judge_calls']} identical; "
            f"{s['same_draft']} from the same draft); "
            f"words A {s['words_mean_a']} / B {s['words_mean_b']}; text similarity {s['similarity_mean']}; "
            f"unsupported claims per section A {s['unsupported_mean_a']} / B {s['unsupported_mean_b']}; "
            f"overall winner was the text shown first in {s['overall_first_shown_wins']}", "",
            "| criterion | B better | A better | tie | B win rate (decided) | p |", "|---|---|---|---|---|---|",
        ]
        for criterion, c in s["criteria"].items():
            rate = f"{c['b_win_rate']:.0%}" if c["b_win_rate"] is not None else "-"
            lines.append(f"| {criterion} | {c['b_wins']} | {c['a_wins']} | {c['ties']} | {rate} | {c['p_sign']} |")
        if s["failed"]:
            lines += ["", f"Failed judgements: {len(s['failed'])}: " + "; ".join(s["failed"][:5])]
        lines.append("")
    return "\n".join(lines)


# --------------------------------------------------------------------- cost
def run_cost(out: Path) -> dict[str, Any]:
    by_role: dict[str, Counter] = defaultdict(Counter)
    usage = out / "llm_usage.jsonl"
    for line in usage.read_text(encoding="utf-8").splitlines() if usage.is_file() else []:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if row.get("kind") != "chat":
            continue
        role = by_role[str(row.get("label") or "?")]
        if row.get("status") != "ok":  # a failed attempt (retried): counted apart, no tokens, no latency
            role["failed_attempts"] += 1
            continue
        role["requests"] += 1
        role["tokens"] += int(row.get("total_tokens") or 0)
        role["completion_tokens"] += int(row.get("completion_tokens") or 0)
        role["seconds"] += float(row.get("latency_s") or 0.0)
    meta = json.loads((out / "run_meta.json").read_text(encoding="utf-8")) if (out / "run_meta.json").is_file() else {}
    rounds: Counter = Counter()
    issues: dict[str, Counter] = defaultdict(Counter)
    for leaf in load_run(out).values():
        rounds[sum(1 for label in leaf.texts if label.startswith("round"))] += 1
        for label, review in leaf.reviews.items():
            for issue in review.get("issues") or []:
                issues[label][str(issue.get("severity") or "minor")] += 1
    total = sum(c["tokens"] for c in by_role.values())
    return {
        "run": str(out),
        "duration_s": meta.get("duration_sec"),
        "chat_tokens": total,
        "roles": {k: dict(v) for k, v in sorted(by_role.items(), key=lambda kv: -kv[1]["tokens"])},
        "revision_rounds": {str(k): v for k, v in sorted(rounds.items())},
        "issues_by_review": {k: dict(v) for k, v in sorted(issues.items())},
    }


LOOP_ROLES = ("book.reviewer", "book.reviser", "book.verifier", "book.citation_support", "book.citation_support_second")
SERIOUS = ("major", "critical")


def _median(values: list[float]) -> float | None:
    if not values:
        return None
    middle = statistics.median(values)
    return int(middle) if float(middle).is_integer() else middle


def run_outcomes(out: Path) -> dict[str, Any]:
    """See `outcomes` in the module docstring. Verdicts are counted per round
    (an issue left open in round 1 is judged again in round 2), the end state
    from each leaf's final review; fallbacks are the targeted rounds the
    engine rewrote whole instead (`operations.fallback` in the version log)."""
    outcomes: Counter = Counter()
    by_round: dict[int, Counter] = defaultdict(Counter)
    open_serious_verdicts = rounds = kept = new_issues = 0
    hunks: list[float] = []
    touched: list[float] = []
    for path in sorted((out / "section_revisions").glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        for index, r in enumerate(data.get("rounds") or [], start=1):
            rounds += 1
            new_issues += len(r.get("new_issues") or [])
            for issue in r.get("issues") or []:
                outcomes[str(issue.get("outcome"))] += 1
                by_round[index][str(issue.get("outcome"))] += 1
                if issue.get("outcome") == "open" and issue.get("severity") in SERIOUS:
                    open_serious_verdicts += 1
            if r.get("kept", True):
                kept += 1
                a, b = str(r.get("before") or "").split(), str(r.get("after") or "").split()
                ops = [op for op in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes() if op[0] != "equal"]
                hunks.append(len(ops))
                touched.append(sum(max(i2 - i1, j2 - j1) for _t, i1, i2, j1, j2 in ops) / max(1, len(a)))
    # The end state: what each leaf's last review still lists (the verifier's, after a revision).
    end_open: Counter = Counter()
    for path in sorted((out / "section_reviews").glob("*.json")):
        if not path.stem.endswith("_revised") and (out / "section_reviews" / f"{path.stem}_revised.json").is_file():
            continue
        for issue in json.loads(path.read_text(encoding="utf-8")).get("issues") or []:
            if issue.get("severity") in SERIOUS:
                end_open[str(issue.get("type") or "?")] += 1
    fallbacks: Counter = Counter()
    for path in sorted((out / VERSIONS).glob("*.json")) if (out / VERSIONS).is_dir() else []:
        texts = json.loads(path.read_text(encoding="utf-8")).get("texts") or {}
        for label, text in texts.items():
            operations = text.get("operations") if label.startswith("round") and isinstance(text, dict) else None
            if isinstance(operations, dict):
                fallbacks[str(operations.get("fallback") or "applied")] += 1
    loop: Counter = Counter()
    revise_after_consistency = 0
    consistency_seen = False
    for line in (out / "llm_usage.jsonl").read_text(encoding="utf-8").splitlines() if (out / "llm_usage.jsonl").is_file() else []:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if row.get("kind") != "chat":
            continue
        label = row.get("label")
        consistency_seen = consistency_seen or label == "book.consistency"
        if label not in LOOP_ROLES:
            continue
        if label == "book.reviser" and consistency_seen:
            # A consistency patch, not a revision round (the log is one run's: the consistency pass
            # follows every leaf's loop - a resumed run that appended to it would need a boundary).
            revise_after_consistency += row.get("status") == "ok"
            continue
        loop["seconds"] += float(row.get("latency_s") or 0.0)  # failed attempts take time too
        if row.get("status") != "ok":
            continue
        loop[f"{label}:requests"] += 1
        loop["tokens"] += int(row.get("total_tokens") or 0)
    meta = json.loads((out / "run_meta.json").read_text(encoding="utf-8")) if (out / "run_meta.json").is_file() else {}
    support = (meta.get("stats") or {}).get("citation_support") or {}
    addressed = sum(outcomes.values())
    share = lambda c: round(c["fixed"] / sum(c.values()), 3) if sum(c.values()) else None  # noqa: E731
    return {
        "run": str(out),
        "issue_verdicts": addressed,
        "outcomes": dict(outcomes),
        "fixed_share": share(outcomes),
        "fixed_share_by_round": {str(k): {"fixed": v["fixed"], "of": sum(v.values()), "share": share(v)} for k, v in sorted(by_round.items())},
        "open_serious_verdicts": open_serious_verdicts,
        "open_serious_at_end": sum(end_open.values()),
        "open_serious_at_end_by_type": dict(end_open.most_common()),
        "new_issues": new_issues,
        "flagged_citations": support.get("flagged"),
        "uncited_claims": support.get("uncited"),
        "rounds": rounds,
        "rounds_kept": kept,
        "targeted_fallbacks": dict(fallbacks),
        "consistency_patches": revise_after_consistency,
        "loop_tokens": loop["tokens"],
        "loop_tokens_per_round": round(loop["tokens"] / rounds) if rounds else None,
        "loop_request_minutes": round(loop["seconds"] / 60, 1),
        "hunks_per_round_median": _median(hunks),
        "words_touched_median": round(_median(touched), 3) if touched else None,
    }


def render_outcomes(rows: list[dict[str, Any]]) -> str:
    lines = [
        "# Review-loop benchmark: outcomes", "",
        "Verdicts are per round (an issue left open in round 1 is judged again in round 2); `open at end` is what the "
        "last review of each leaf still lists (major and critical); loop tokens and time leave out consistency patches.", "",
        "| run | issue verdicts | fixed | fixed by round | open verdicts (serious) | open at end (serious) | flagged citations | "
        "uncited claims | loop tokens (per round) | loop request-min | targeted fallbacks | hunks / words touched |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        o = r["outcomes"]
        by_round = ", ".join(f"r{k} {v['fixed']}/{v['of']}" for k, v in r["fixed_share_by_round"].items())
        fallbacks = ", ".join(f"{k} {v}" for k, v in r["targeted_fallbacks"].items()) or "-"
        lines.append(
            f"| `{Path(r['run']).name}` | {r['issue_verdicts']} | {o.get('fixed', 0)} ({r['fixed_share']}) | {by_round} | "
            f"{o.get('open', 0)} ({r['open_serious_verdicts']}) | {r['open_serious_at_end']} | {r['flagged_citations']} | "
            f"{r['uncited_claims']} | {r['loop_tokens']} ({r['loop_tokens_per_round']}) | {r['loop_request_minutes']} | "
            f"{fallbacks} | {r['hunks_per_round_median']} / {r['words_touched_median']} |"
        )
    return "\n".join(lines)


def render_cost(costs: list[dict[str, Any]]) -> str:
    lines = ["# Review-loop benchmark: cost", ""]
    for c in costs:
        lines += [
            f"## `{c['run']}`", "",
            f"Wall time {c['duration_s']} s; chat tokens {c['chat_tokens']}; leaves by revision rounds {c['revision_rounds']}", "",
            "| role | requests | failed attempts | tokens | share | mean latency s |", "|---|---|---|---|---|---|",
        ]
        for role, r in c["roles"].items():
            share = r["tokens"] / c["chat_tokens"] if c["chat_tokens"] else 0
            lines.append(
                f"| {role} | {r.get('requests', 0)} | {r.get('failed_attempts', 0)} | {r.get('tokens', 0)} | {share:.1%} | "
                f"{r.get('seconds', 0.0) / max(1, r.get('requests', 0)):.1f} |"
            )
        lines += ["", "Review issues (critical / major / minor) of each text:", ""]
        for label, counts in c["issues_by_review"].items():
            lines.append(f"- {label}: {counts.get('critical', 0)} / {counts.get('major', 0)} / {counts.get('minor', 0)}")
        lines.append("")
    return "\n".join(lines)


# ------------------------------------------------------------------- replay
def prepare_replay(base: Path, target: Path, input_path: Path | None = None) -> int:
    """Copy what a resumed run needs from `base` into `target` and turn every
    leaf's logged draft into its finished draft stage (`input_path`: the spec
    the replay runs with, when it is not the base run's file). Returns the
    number of drafts."""
    if target.exists() and any(target.iterdir()):
        raise SystemExit(f"{target} is not empty")
    target.mkdir(parents=True, exist_ok=True)
    for name in ("structure_graph.json", "book_structure.json", "kb_sources.json", "glossary.json", "kb_figures.json", "references.csl.json"):
        if (base / name).is_file():
            shutil.copy2(base / name, target / name)
    if (base / "figures").is_dir():
        shutil.copytree(base / "figures", target / "figures")
    engine_dir = Path(".kb_cache") / "engine"
    shutil.copytree(
        base / ".kb_cache", target / ".kb_cache",
        ignore=lambda folder, names: [n for n in names if Path(folder) == base / engine_dir],
    )
    graph = DocGraph.load(target / "structure_graph.json")
    if input_path is not None:
        # The engine resumes only for the same spec content; another spec would draft everything again.
        stored = str(graph.attrs.get("input_sha256") or "")
        if stored and hashlib.sha256(input_path.read_bytes()).hexdigest() != stored:
            shutil.rmtree(target)
            raise SystemExit(f"{input_path} is not the spec the base run was made from: a replay would write new drafts")
        graph.attrs["input_path"] = str(input_path.resolve())
    count = 0
    for key in graph.leaves():
        graph.nodes[key]["content_file_path"] = ""
        log = base / VERSIONS / f"{key}.json"
        if not log.is_file():
            continue
        data = json.loads(log.read_text(encoding="utf-8"))
        draft = data.get("draft")
        if not isinstance(draft, dict) or not draft.get("body"):
            continue
        (target / WORK).mkdir(parents=True, exist_ok=True)
        (target / VERSIONS).mkdir(parents=True, exist_ok=True)
        (target / WORK / f"{key}.draft.json").write_text(
            json.dumps({"fingerprint": data["fingerprint"], "data": draft}, ensure_ascii=False), encoding="utf-8",
        )
        (target / VERSIONS / f"{key}.json").write_text(
            json.dumps({"fingerprint": data["fingerprint"], "draft": draft, "texts": {"draft": {"body": draft["body"]}}}, ensure_ascii=False),
            encoding="utf-8",
        )
        count += 1
    graph.save(target / "structure_graph.json")
    return count


# --------------------------------------------------------------------- main
@contextlib.contextmanager
def _fake_llm(enabled: bool):
    if not enabled:
        yield None
        return
    sys.path.insert(0, str(REPO_ROOT / "tests" / "engine"))
    from fake_llm import FakeLLM  # noqa: PLC0415

    yield FakeLLM().transport()


async def amain_judge(args: argparse.Namespace) -> int:
    specs = [PairSpec.parse(p) for p in args.pair]
    out = Path(args.out or REPO_ROOT / "output" / "bench" / f"review-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}")
    out.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    if args.fake_llm:
        env.update(AUTOGENBOOK_LLM_BASE_URL="http://fake.local/v1", AUTOGENBOOK_LLM_API_KEY="fake")
    model = args.judge or env.get("AUTOGENBOOK_JUDGE_MODEL") or "kimi-k3.1-pro"
    ledger = UsageLedger(None)
    summaries = []
    with _fake_llm(args.fake_llm) as transport:
        llm = LLMClient(llm_settings_from_env(env), ledger=ledger, sink=MemorySink(), concurrency=args.concurrency, transport=transport)
        try:
            for spec in specs:
                print(f"[review bench] {spec.name} ...", flush=True)
                summaries.append(summarize(await judge_pair(llm, ledger, spec, model, args.effort, args.seed, args.concurrency)))
        finally:
            await llm.aclose()
    report = {"judge": model, "effort": args.effort, "seed": args.seed, "pairs": summaries}
    (out / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    text = render_judge(summaries, model, args.effort, args.seed)
    (out / "report.md").write_text(text, encoding="utf-8")
    print(text)
    print(f"[review bench] report: {out}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    judge = sub.add_parser("judge", help="pairwise blind judgements")
    judge.add_argument("--pair", nargs="+", required=True, help="NAME=RUN_A:LABEL_A,RUN_B:LABEL_B")
    judge.add_argument("--judge", default=None, help="judge model (default AUTOGENBOOK_JUDGE_MODEL, else kimi-k3.1-pro)")
    judge.add_argument("--effort", default="low", help="the judge's reasoning effort")
    judge.add_argument("--seed", type=int, default=249)
    judge.add_argument("--concurrency", type=int, default=3, help="parallel requests (the e-INFRA key allows ~4 in total)")
    judge.add_argument("--fake-llm", action="store_true", help="smoke-test the harness against the fake LLM")
    judge.add_argument("--out", default=None)
    replay = sub.add_parser("replay", help="prepare a run directory that replays the loop from a base run's drafts")
    replay.add_argument("--from", dest="base", required=True)
    replay.add_argument("--to", dest="target", required=True)
    replay.add_argument("--input", default=None, help="the spec the replay runs with (default: the base run's)")
    cost = sub.add_parser("cost", help="tokens, time, rounds and review issues per run")
    cost.add_argument("runs", nargs="+")
    cost.add_argument("--json", action="store_true")
    outcomes = sub.add_parser("outcomes", help="issues fixed/open after verification, flagged citations, loop cost, change size")
    outcomes.add_argument("runs", nargs="+")
    outcomes.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    if args.command == "judge":
        return asyncio.run(amain_judge(args))
    if args.command == "replay":
        spec = Path(args.input).expanduser() if args.input else None
        count = prepare_replay(Path(args.base).expanduser(), Path(args.target).expanduser(), spec)
        print(f"[review bench] {count} draft(s) ready in {args.target}; now run the engine there with --resume")
        return 0
    if args.command == "outcomes":
        rows = [run_outcomes(Path(r).expanduser()) for r in args.runs]
        print(json.dumps(rows, ensure_ascii=False, indent=1) if args.json else render_outcomes(rows))
        return 0
    costs = [run_cost(Path(r).expanduser()) for r in args.runs]
    print(json.dumps(costs, ensure_ascii=False, indent=1) if args.json else render_cost(costs))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
