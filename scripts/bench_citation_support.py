"""Citation-support benchmark (issue #354): how often does a section cite an
excerpt that does not support the sentence, and how well does a detector find
those citations?

A citation key names one retrieved excerpt (or a page of a source), so every
cited sentence of a finished book run can be paired with the text it cites
(`engine.pipeline.support`): the excerpt the writer was shown under that key
(the run's version log, `out/.kb_cache/engine/versions/<key>.json`), else the
knowledge-base chunk itself. The pairs are labelled by hand, and detectors are
scored against the labels.

Labels (one per pair, in a JSONL file `{"id": ..., "label": ...}`):

    supports    the excerpt states the sentence's main point (or the part the citation follows); the
                writer's own framing, explanation or example of that point does not count against it
    related     same topic, but the excerpt does not state the sentence's main point
    unrelated   the excerpt is about something else
    neighbour   the excerpt does not support this sentence but supports the sentence before or after it

Commands:

    sample RUN_OUT --kb KB_DIR [--n 150] [--seed 354] --out items.jsonl
        Every cited (sentence, key) pair of the run's sections, or a seeded
        random sample of `--n` of them, with the cited excerpt.
    sheet items.jsonl [--window 700 | --grouped]
        The pairs as a text sheet for labelling by hand (the excerpt cut to
        the window that best matches the sentence; `--window 0`: whole;
        `--grouped`: per section, each excerpt listed once, whole).
    score items.jsonl --method judge|rerank|embed [--model M] [--effort E] --out scores.jsonl
        A support score per pair (higher: more supported). `judge` is the
        engine's checker (`engine.pipeline.support.judge_support`, one
        request per section): 1 supported, 0.5 partial, 0 unsupported.
        `rerank`: the reranker's relevance of the excerpt to the sentence;
        `embed`: cosine similarity of their embeddings. Each scores file
        records its requests, tokens and seconds.
    report items.jsonl --labels labels.jsonl [--scores a.jsonl ...]
        Label rates, and per detector the precision and recall of flagging
        a citation that does not support its sentence at each threshold.

Usage (from the repo root; LLM settings from the usual environment):

    python scripts/bench_citation_support.py sample out/ --kb kb/ --out items.jsonl
    python scripts/bench_citation_support.py score items.jsonl --method judge --effort low --out judge.jsonl
    python scripts/bench_citation_support.py score items.jsonl --method judge --fake-llm --out fake.jsonl  # no key

Local only, never in CI.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import hashlib
import json
import os
import random
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import numpy as np  # noqa: E402

from engine.assemble.citations import CitationIndex  # noqa: E402
from engine.config import llm_settings_from_env  # noqa: E402
from engine.events import MemorySink  # noqa: E402
from engine.llm.client import LLMClient  # noqa: E402
from engine.llm.usage import UsageLedger  # noqa: E402
from engine.pipeline.support import CitedPair, CitedSentence, Excerpts, cited_pairs, judge_support  # noqa: E402
from engine.retrieval.context import best_window  # noqa: E402
from engine.retrieval.dense import RemoteEmbeddings  # noqa: E402
from engine.retrieval.kb import KnowledgeBase  # noqa: E402
from engine.retrieval.rerank import RemoteReranker, RerankFailed, RerankUnavailable  # noqa: E402

LABELS = ("supports", "related", "unrelated", "neighbour")
# A citation the check should flag: its excerpt does not support the sentence it is attached to.
NOT_SUPPORTING = frozenset({"related", "unrelated", "neighbour"})
JUDGE_SCORES = {"supported": 1.0, "partial": 0.5, "unsupported": 0.0}
RERANK_INSTRUCTION = "Given a claim from a textbook, retrieve the passage that states it"
EMBED_INSTRUCTION = "Given a claim from a textbook, retrieve source passages that state it"


# ------------------------------------------------------------------ sample
def _item_id(section: str, sentence: CitedSentence, key: str) -> str:
    return hashlib.sha256(f"{section}\x1f{sentence.start}\x1f{key}".encode()).hexdigest()[:10]


def _context_of(out: Path, key: str) -> str:
    """The excerpts the section's author had last (the latest text of its version log with any)."""
    path = out / ".kb_cache" / "engine" / "versions" / f"{key}.json"
    data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    texts = data.get("texts") or {}
    contexts = [t.get("context") for t in texts.values() if isinstance(t, dict) and t.get("context")]
    return str(contexts[-1]) if contexts else ""


def collect(out: Path, kb_dir: Path | None) -> list[dict[str, Any]]:
    """Every checkable cited pair of the run in `out` (sections in key order)."""
    index = CitationIndex.from_kb_sources(json.loads((out / "kb_sources.json").read_text(encoding="utf-8")))
    kb = KnowledgeBase.load_cached(kb_dir, out / ".kb_cache") if kb_dir is not None else None
    items: list[dict[str, Any]] = []
    for path in sorted((out / "sections").glob("*.md")):
        excerpts = Excerpts(_context_of(out, path.stem), kb)
        pairs, _unchecked = cited_pairs(path.read_text(encoding="utf-8"), index, excerpts)
        for pair in pairs:
            ref = index.lookup(pair.key)
            items.append({
                "id": _item_id(path.stem, pair.sentence, pair.key), "section": path.stem, "key": pair.key,
                "source": ref.file_name if ref is not None else "", "loc": ref.loc if ref is not None else "",
                "sentence": pair.sentence.text, "previous": pair.sentence.previous, "following": pair.sentence.following,
                "start": pair.sentence.start, "end": pair.sentence.end,
                "excerpt": pair.excerpt, "origin": excerpts.origin(pair.key),
            })
    return items


def sample(items: list[dict[str, Any]], n: int, seed: int) -> list[dict[str, Any]]:
    if n <= 0 or n >= len(items):
        return items
    chosen = set(random.Random(seed).sample(range(len(items)), n))
    return [item for i, item in enumerate(items) if i in chosen]


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def write_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")


def grouped_sheet(items: list[dict[str, Any]]) -> str:
    """The pairs per section, each excerpt listed once (whole) and each pair as
    `id  sentence -> E<n>`: shorter to read when sections cite an excerpt often."""
    blocks = []
    by_section: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in items:
        by_section[item["section"]].append(item)
    for section, group in by_section.items():
        labels: dict[str, str] = {}
        lines = [f"# Section {section}"]
        for item in group:
            if item["excerpt"] not in labels:
                labels[item["excerpt"]] = f"E{len(labels) + 1}"
                lines.append(f"[{labels[item['excerpt']]}] {item['source']} {item['loc']}: {item['excerpt']}")
        lines.append("")
        for item in group:
            lines.append(f"{item['id']} -> {labels[item['excerpt']]}: {item['sentence']}")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks) + "\n"


def sheet(items: list[dict[str, Any]], window: int) -> str:
    blocks = []
    for number, item in enumerate(items, start=1):
        excerpt = item["excerpt"] if window <= 0 else best_window(item["excerpt"], item["sentence"], window)
        blocks.append(
            f"## {number}. {item['id']}  [{item['section']}] {item['source']} {item['loc']} ({item['origin']})\n"
            f"BEFORE: {item['previous'][:300]}\nSENTENCE: {item['sentence']}\nAFTER: {item['following'][:300]}\n"
            f"EXCERPT: {excerpt}\n"
        )
    return "\n".join(blocks)


# ------------------------------------------------------------------- score
def _pair(item: dict[str, Any]) -> CitedPair:
    sentence = CitedSentence(
        start=int(item["start"]), end=int(item["end"]), text=item["sentence"], keys=(item["key"],),
        previous=item.get("previous", ""), following=item.get("following", ""),
    )
    return CitedPair(sentence, item["key"], item["excerpt"])


@contextlib.contextmanager
def _fake_llm(enabled: bool):
    if not enabled:
        yield None
        return
    sys.path.insert(0, str(REPO_ROOT / "tests" / "engine"))
    from fake_llm import FakeLLM  # noqa: PLC0415

    yield FakeLLM().transport()


async def score(items: list[dict[str, Any]], method: str, *, model: str | None, effort: str | None, fake: bool,
                concurrency: int) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    env = dict(os.environ)
    if fake:
        env.update(AUTOGENBOOK_LLM_BASE_URL="http://fake.local/v1", AUTOGENBOOK_LLM_API_KEY="fake")
    ledger = UsageLedger(None)
    rows: list[dict[str, Any]] = []
    t0 = time.perf_counter()
    with _fake_llm(fake) as transport:
        llm = LLMClient(llm_settings_from_env(env), ledger=ledger, sink=MemorySink(), concurrency=concurrency, transport=transport)
        try:
            if method == "judge":
                by_section: dict[str, list[dict[str, Any]]] = defaultdict(list)
                for item in items:
                    by_section[item["section"]].append(item)
                gate = asyncio.Semaphore(concurrency)

                async def one(section: str, group: list[dict[str, Any]]) -> None:
                    async with gate:
                        try:
                            verdicts = await judge_support(llm, [_pair(i) for i in group], model=model, reasoning_effort=effort, node_key=section)
                        except Exception as exc:  # noqa: BLE001 - one failed section is a row of misses, not a lost run
                            print(f"[citation bench] section {section}: {type(exc).__name__}: {exc}", file=sys.stderr)
                            verdicts = [None] * len(group)
                    for item, verdict in zip(group, verdicts):
                        rows.append({"id": item["id"], "score": JUDGE_SCORES[verdict.verdict] if verdict else None,
                                     "verdict": verdict.verdict if verdict else None, "reason": verdict.reason if verdict else ""})

                await asyncio.gather(*(one(s, g) for s, g in by_section.items()))
            elif method == "rerank":
                base = env.get("AUTOGENBOOK_RERANK_BASE_URL") or llm.settings.base_url
                reranker = RemoteReranker(llm, model=model or env.get("AUTOGENBOOK_RERANK_MODEL") or "qwen3-reranker-4b", base_url=base,
                                          api_key=env.get("AUTOGENBOOK_RERANK_API_KEY") or llm.settings.api_key)
                if "qwen" in reranker.model.lower():
                    reranker.query_format = f"<Instruct>: {RERANK_INSTRUCTION}\n<Query>: {{}}"
                for item in items:
                    try:
                        [value] = await reranker.rerank(item["sentence"], [item["excerpt"]])
                    except (RerankFailed, RerankUnavailable) as exc:
                        print(f"[citation bench] {item['id']}: {exc}", file=sys.stderr)
                        rows.append({"id": item["id"], "score": None})
                        continue
                    rows.append({"id": item["id"], "score": float(value)})
            elif method == "embed":
                embedder = RemoteEmbeddings(llm, model=model or env.get("AUTOGENBOOK_EMBED_MODEL") or "qwen3-embedding-4b",
                                            base_url=env.get("AUTOGENBOOK_EMBED_BASE_URL") or llm.settings.base_url,
                                            api_key=env.get("AUTOGENBOOK_EMBED_API_KEY") or llm.settings.api_key, instruction=EMBED_INSTRUCTION)
                queries = await embedder.embed([i["sentence"] for i in items], kind="query")
                docs = await embedder.embed([i["excerpt"] for i in items], kind="document")
                for item, value in zip(items, np.sum(queries * docs, axis=1)):
                    rows.append({"id": item["id"], "score": float(value)})
            else:
                raise SystemExit(f"unknown method {method}")
        finally:
            await llm.aclose()
    totals = ledger.totals()
    cost = {"method": method, "model": model, "effort": effort, "pairs": len(items), "sections": len({i["section"] for i in items}),
            "requests": ledger.request_count, "total_tokens": totals.get("total_tokens", 0),
            "seconds": round(time.perf_counter() - t0, 1)}
    return rows, cost


# ------------------------------------------------------------------ report
def threshold_table(labels: dict[str, str], scores: dict[str, float | None], thresholds: list[float]) -> list[dict[str, Any]]:
    """Flag a pair when its score is below a threshold. A labelled pair without
    a score (missing, or None) is never flagged: a positive one is a miss.
    Precision is None when nothing is flagged."""
    out = []
    positives = {i for i, label in labels.items() if label in NOT_SUPPORTING}
    for threshold in thresholds:
        flagged = {i for i, s in scores.items() if i in labels and s is not None and s < threshold}
        hit = len(flagged & positives)
        precision = round(hit / len(flagged), 3) if flagged else None
        recall = hit / len(positives) if positives else 1.0
        by_label = Counter(labels[i] for i in flagged)
        out.append({"threshold": threshold, "flagged": len(flagged), "precision": precision, "recall": round(recall, 3),
                    "flagged_by_label": dict(by_label)})
    return out


def report(items: list[dict[str, Any]], labels: dict[str, str], score_files: list[Path]) -> str:
    ids = [i["id"] for i in items if i["id"] in labels]
    counts = Counter(labels[i] for i in ids)
    lines = [f"# Citation-support benchmark", "", f"{len(ids)} labelled pairs of {len(items)}", ""]
    lines += ["| label | pairs | share |", "|---|---:|---:|"]
    for label in LABELS:
        lines.append(f"| {label} | {counts[label]} | {counts[label] / max(1, len(ids)):.1%} |")
    by_origin = Counter((i["origin"], labels[i["id"]] in NOT_SUPPORTING) for i in items if i["id"] in labels)
    lines += ["", "Not supporting by excerpt origin: " + ", ".join(
        f"{o}: {by_origin[(o, True)]}/{by_origin[(o, True)] + by_origin[(o, False)]}" for o in sorted({o for o, _ in by_origin}))]
    for path in score_files:
        rows = read_jsonl(path)
        meta = rows[0] if rows and "method" in rows[0] else {}
        scores = {r["id"]: r.get("score") for r in rows if "id" in r}
        values = sorted({s for s in scores.values() if s is not None})
        if meta.get("method") == "judge":
            thresholds = [0.25, 0.75]  # unsupported only; partial or unsupported
        else:
            thresholds = sorted({round(float(q), 3) for q in np.quantile(values, np.linspace(0.05, 0.6, 12))}) if values else []
        lines += ["", f"## {path.name}: {meta.get('method')} {meta.get('model') or ''} {meta.get('effort') or ''}".rstrip(),
                  "", f"cost: {meta.get('requests')} requests, {meta.get('total_tokens')} tokens, {meta.get('seconds')} s "
                  f"for {meta.get('pairs')} pairs in {meta.get('sections')} sections", "",
                  "| flag below | flagged | precision | recall | flagged by label |", "|---:|---:|---:|---:|---|"]
        for row in threshold_table({i: labels[i] for i in ids}, scores, thresholds):
            precision = "n/a" if row["precision"] is None else f"{row['precision']:.2f}"
            lines.append(f"| {row['threshold']} | {row['flagged']} | {precision} | {row['recall']:.2f} | {row['flagged_by_label']} |")
        missing = sum(1 for i in ids if scores.get(i) is None)
        if missing:
            lines.append(f"\n{missing} labelled pair(s) without a score")
    return "\n".join(lines) + "\n"


# -------------------------------------------------------------------- main
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    s = sub.add_parser("sample", help="cited (sentence, excerpt) pairs of a finished run")
    s.add_argument("run")
    s.add_argument("--kb", default=None, help="the run's knowledge-base directory (excerpts of keys the writer was not shown)")
    s.add_argument("--n", type=int, default=0, help="a random sample of this many pairs (0: all)")
    s.add_argument("--seed", type=int, default=354)
    s.add_argument("--out", required=True)
    sh = sub.add_parser("sheet", help="the pairs as a text sheet for labelling")
    sh.add_argument("items")
    sh.add_argument("--window", type=int, default=700)
    sh.add_argument("--grouped", action="store_true", help="per section, each excerpt once (whole)")
    sc = sub.add_parser("score", help="a detector's support score per pair")
    sc.add_argument("items")
    sc.add_argument("--method", choices=("judge", "rerank", "embed"), required=True)
    sc.add_argument("--model", default=None)
    sc.add_argument("--effort", default=None, help="the judge's reasoning effort")
    sc.add_argument("--concurrency", type=int, default=3, help="parallel requests (the e-INFRA key allows ~4 in total)")
    sc.add_argument("--fake-llm", action="store_true", help="smoke-test the harness against the fake LLM")
    sc.add_argument("--out", required=True)
    r = sub.add_parser("report", help="label rates and detector precision/recall")
    r.add_argument("items")
    r.add_argument("--labels", required=True)
    r.add_argument("--scores", nargs="*", default=[])
    args = parser.parse_args(argv)

    if args.command == "sample":
        items = sample(collect(Path(args.run).expanduser(), Path(args.kb).expanduser() if args.kb else None), args.n, args.seed)
        write_jsonl(Path(args.out), items)
        print(f"[citation bench] {len(items)} pair(s) in {len({i['section'] for i in items})} section(s) -> {args.out}")
        return 0
    items = read_jsonl(Path(args.items))
    if args.command == "sheet":
        print(grouped_sheet(items) if args.grouped else sheet(items, args.window))
        return 0
    if args.command == "score":
        rows, cost = asyncio.run(score(items, args.method, model=args.model, effort=args.effort, fake=args.fake_llm, concurrency=args.concurrency))
        write_jsonl(Path(args.out), [cost, *rows])
        print(f"[citation bench] {json.dumps(cost)}")
        return 0
    labels = {row["id"]: row["label"] for row in read_jsonl(Path(args.labels))}
    unknown = sorted({label for label in labels.values() if label not in LABELS})
    if unknown:
        raise SystemExit(f"unknown label(s): {', '.join(unknown)}")
    print(report(items, labels, [Path(p) for p in args.scores]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
