"""Citation-support benchmark (issue #354): how often does a section cite an
excerpt that does not support the sentence, and how well does a detector find
those citations?

A citation key names one retrieved excerpt (or a page of a source), so every
cited sentence of a finished book run can be paired with the text it cites
(`engine.pipeline.support`): the excerpt the writer was shown under that key
(the run's version log, `out/.kb_cache/engine/versions/<key>.json`), else the
knowledge-base chunk itself. The pairs are labelled by hand, and detectors are
scored against the labels.

Labels (one per pair, in a JSONL file `{"id": ..., "label": ...}`, or the `label` column of the
CSV sheet `sheet --csv` writes, so a person can fill it in):

    supports    the excerpt states the sentence's main point (or the part the citation follows); the
                writer's own framing, explanation or example of that point does not count against it
    related     same topic, but the excerpt does not state the sentence's main point
    unrelated   the excerpt is about something else
    neighbour   the excerpt does not support this sentence but supports the sentence before or after it
    inference   the excerpt states premises and the sentence draws its own conclusion from them
                (a generalisation, a cause, a comparison the excerpt does not make)

Commands:

    sample RUN_OUT --kb KB_DIR [--tag T] [--lang cs] [--text draft] [--n 150] [--seed 354] --out items.jsonl
        Every cited (sentence, key) pair of the run's sections, or a seeded
        random sample of `--n` of them, with the cited excerpt and the whole
        cited page (`page`). `--tag` names the run (ids and sections are
        prefixed with it, so pairs of several runs can be scored together);
        `--lang` defaults to the run's `book_structure.json` language;
        `--text draft` takes the writer's drafts from the version log instead
        of the finished sections: the citations before the check acted on
        them (the finished text is what the check let through, so it
        over-represents what it misses).
    pick items.jsonl ... --per-lang 90 [--seed 371] --out set.jsonl
        A seeded sample of that many pairs per language, spread evenly over
        the runs (tags).
    sheet items.jsonl [--window 700 | --grouped | --csv sheet.csv]
        The pairs as a text sheet for labelling by hand (the excerpt cut to
        the window that best matches the sentence; `--window 0`: whole;
        `--grouped`: per section, each excerpt listed once, whole; `--csv`:
        a spreadsheet with an empty `label` column for a person to fill in).
    agree items.jsonl --labels a.jsonl b.jsonl|b.csv
        Agreement of two labellings: Cohen's kappa over the five labels and
        over supports / does not support, per language, and the pairs they
        disagree on.
    score items.jsonl --method judge|rerank|embed [--model M] [--effort E] [--excerpt page] --out scores.jsonl
        A support score per pair (higher: more supported). `judge` is the
        engine's checker (`engine.pipeline.support.judge_support`, one
        request per section): 1 supported, 0.5 partial, 0 unsupported.
        `rerank`: the reranker's relevance of the excerpt to the sentence;
        `embed`: cosine similarity of their embeddings. Each scores file
        records its requests, tokens and seconds.
        `--excerpt page`: the judge reads the whole cited page instead of the
        excerpt the key names.
    report items.jsonl --labels labels.jsonl [--scores a.jsonl ...]
        Label rates, and per detector the precision and recall of flagging
        a citation that does not support its sentence at each threshold; for
        a judge, per language and per label, with 95 % Wilson intervals.
    regress items.jsonl --labels labels.jsonl --expect expected.json [--record] [--model M] [--effort E]
        Scores the set with the judge as the gateway serves it now and fails
        (exit 1, loudly) against the per-pair verdicts recorded in
        `expected.json` (`--record` writes them): a pair left without a
        verdict, a new flag on a supported pair, or a net loss of 3 or more
        correct flags in a language or in all; it names the pairs that flipped.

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
from engine.retrieval.ids import parse_kb_key  # noqa: E402
from engine.retrieval.kb import KnowledgeBase  # noqa: E402
from engine.retrieval.rerank import RemoteReranker, RerankFailed, RerankUnavailable  # noqa: E402

LABELS = ("supports", "related", "unrelated", "neighbour", "inference")
# A citation the check should flag: its excerpt does not support the sentence it is attached to.
NOT_SUPPORTING = frozenset({"related", "unrelated", "neighbour", "inference"})
# The judge flags a pair whose score is below this: `unsupported` only (the engine check).
JUDGE_FLAG = 0.25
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


def page_text(kb: KnowledgeBase | None, key: str) -> str:
    """The whole page (or slide) of the source a key cites, from the run's
    knowledge base: every chunk of that page, in order. "" when unknown."""
    if kb is None:
        return ""
    chunk = next((c for c in kb.chunks if c.cite_key == key), None)
    if chunk is not None:
        source, page, slide = chunk.source_id, chunk.page, chunk.slide
    else:
        parsed = parse_kb_key(key)
        if parsed is None or not parsed.source_level:
            return ""
        source = parsed.source_id
        page, slide = (parsed.number, None) if parsed.kind == "page" else (None, parsed.number)
    if page is None and slide is None:
        return ""
    texts = [c.text for c in kb.chunks if c.source_id == source and c.page == page and c.slide == slide]
    return "\n\n".join(texts)


def _language(out: Path) -> str:
    path = out / "book_structure.json"
    data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    return str(data.get("language") or "") if isinstance(data, dict) else ""


def _draft(out: Path, key: str) -> tuple[str, str]:
    """A section's draft as the writer returned it, and the excerpts it was shown (the version log)."""
    path = out / ".kb_cache" / "engine" / "versions" / f"{key}.json"
    data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    draft = (data.get("texts") or {}).get("draft") or {}
    return str(draft.get("body") or ""), str(draft.get("context") or "")


def collect(out: Path, kb_dir: Path | None, *, tag: str = "", lang: str = "", text: str = "final") -> list[dict[str, Any]]:
    """Every checkable cited pair of the run in `out` (sections in key order):
    of the finished sections, or (`text="draft"`) of the drafts the writer
    returned, before the review loop and its citation check changed anything -
    the population the check works on."""
    index = CitationIndex.from_kb_sources(json.loads((out / "kb_sources.json").read_text(encoding="utf-8")))
    kb = KnowledgeBase.load_cached(kb_dir, out / ".kb_cache") if kb_dir is not None else None
    lang = lang or _language(out)
    items: list[dict[str, Any]] = []
    for path in sorted((out / "sections").glob("*.md")):
        if text == "draft":
            body, context = _draft(out, path.stem)
        else:
            body, context = path.read_text(encoding="utf-8"), _context_of(out, path.stem)
        excerpts = Excerpts(context, kb)
        pairs, _unchecked = cited_pairs(body, index, excerpts)
        section = f"{tag}/{path.stem}" if tag else path.stem
        for pair in pairs:
            ref = index.lookup(pair.key)
            items.append({
                "id": (f"{tag}-" if tag else "") + _item_id(path.stem, pair.sentence, pair.key), "section": section,
                "tag": tag, "lang": lang, "key": pair.key,
                "source": ref.file_name if ref is not None else "", "loc": ref.loc if ref is not None else "",
                "sentence": pair.sentence.text, "previous": pair.sentence.previous, "following": pair.sentence.following,
                "start": pair.sentence.start, "end": pair.sentence.end,
                "excerpt": pair.excerpt, "origin": excerpts.origin(pair.key), "page": page_text(kb, pair.key),
            })
    return items


def pick(items: list[dict[str, Any]], per_lang: int, seed: int) -> list[dict[str, Any]]:
    """`per_lang` pairs per language, spread as evenly as the runs allow
    (round robin over each language's tags, each tag's pairs shuffled)."""
    rng = random.Random(seed)
    items = list({i["id"]: i for i in items}.values())  # a pool passed twice counts once
    out: list[dict[str, Any]] = []
    for lang in sorted({i.get("lang", "") for i in items}):
        pools: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for item in items:
            if item.get("lang", "") == lang:
                pools[item.get("tag", "")].append(item)
        for pool in pools.values():
            rng.shuffle(pool)
        order = sorted(pools)
        chosen: list[dict[str, Any]] = []
        while len(chosen) < per_lang and any(pools[t] for t in order):
            for tag in order:
                if pools[tag] and len(chosen) < per_lang:
                    chosen.append(pools[tag].pop())
        out += sorted(chosen, key=lambda i: (i["section"], i["start"]))
    return out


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


CSV_FIELDS = ("id", "lang", "source", "loc", "previous", "sentence", "following", "excerpt", "label", "note")


def write_csv(path: Path, items: list[dict[str, Any]]) -> None:
    """The pairs as a spreadsheet for a person to label: the `label` column
    empty (one of `LABELS`), `note` free."""
    import csv  # noqa: PLC0415

    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=CSV_FIELDS)
        writer.writeheader()
        for item in items:
            writer.writerow({name: item.get(name, "") for name in CSV_FIELDS} | {"label": "", "note": ""})


def read_labels(path: Path) -> dict[str, str]:
    """Labels by pair id, from a JSONL file or a filled-in CSV sheet (empty labels skipped)."""
    if path.suffix.lower() == ".csv":
        import csv  # noqa: PLC0415

        with path.open(encoding="utf-8", newline="") as handle:
            rows = list(csv.DictReader(handle))
    else:
        rows = read_jsonl(path)
    labels = {str(r["id"]): str(r.get("label") or "").strip().lower() for r in rows if r.get("id")}
    labels = {i: label for i, label in labels.items() if label}
    unknown = sorted({label for label in labels.values() if label not in LABELS})
    if unknown:
        raise SystemExit(f"unknown label(s) in {path}: {', '.join(unknown)}")
    return labels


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
def _pair(item: dict[str, Any], excerpt: str = "excerpt") -> CitedPair:
    sentence = CitedSentence(
        start=int(item["start"]), end=int(item["end"]), text=item["sentence"], keys=(item["key"],),
        previous=item.get("previous", ""), following=item.get("following", ""),
    )
    # The whole page when asked for and known, else the excerpt the key names.
    text = (item.get("page") or item["excerpt"]) if excerpt == "page" else item["excerpt"]
    return CitedPair(sentence, item["key"], text)


@contextlib.contextmanager
def _fake_llm(enabled: bool):
    if not enabled:
        yield None
        return
    sys.path.insert(0, str(REPO_ROOT / "tests" / "engine"))
    from fake_llm import FakeLLM  # noqa: PLC0415

    yield FakeLLM().transport()


async def score(items: list[dict[str, Any]], method: str, *, model: str | None, effort: str | None, fake: bool,
                concurrency: int, excerpt: str = "excerpt") -> tuple[list[dict[str, Any]], dict[str, Any]]:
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
                            verdicts = await judge_support(
                                llm, [_pair(i, excerpt) for i in group], model=model, reasoning_effort=effort, node_key=section,
                            )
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
    cost = {"method": method, "model": model or llm.settings.model, "effort": effort, "excerpt": excerpt,
            "pairs": len(items), "sections": len({i["section"] for i in items}),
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


def wilson(hits: int, n: int, z: float = 1.96) -> tuple[float, float] | None:
    """The 95 % Wilson score interval of `hits` of `n`; None for n = 0."""
    if n == 0:
        return None
    p = hits / n
    centre = (p + z * z / (2 * n)) / (1 + z * z / n)
    half = z * ((p * (1 - p) / n + z * z / (4 * n * n)) ** 0.5) / (1 + z * z / n)
    return round(max(0.0, centre - half), 3), round(min(1.0, centre + half), 3)


def judge_metrics(items: list[dict[str, Any]], labels: dict[str, str], scores: dict[str, float | None]) -> dict[str, Any]:
    """Per language (and `all`): pairs, flagged (score below `JUDGE_FLAG`),
    precision and recall of flagging a pair that does not support its
    sentence, each with its 95 % Wilson interval, and per label how many of
    its pairs were flagged. A pair without a score is not flagged."""
    out: dict[str, Any] = {}
    for lang in ["all", *sorted({i.get("lang", "") for i in items if i["id"] in labels})]:
        ids = [i["id"] for i in items if i["id"] in labels and (lang == "all" or i.get("lang", "") == lang)]
        flagged = {i for i in ids if scores.get(i) is not None and scores[i] < JUDGE_FLAG}
        positives = {i for i in ids if labels[i] in NOT_SUPPORTING}
        hit = len(flagged & positives)
        per_label = {}
        for label in LABELS:
            of = [i for i in ids if labels[i] == label]
            if of:
                n_flag = sum(1 for i in of if i in flagged)
                per_label[label] = {"pairs": len(of), "flagged": n_flag, "rate": round(n_flag / len(of), 3), "ci": wilson(n_flag, len(of))}
        out[lang] = {
            "pairs": len(ids), "not_supporting": len(positives), "flagged": len(flagged), "true_flags": hit,
            "precision": round(hit / len(flagged), 3) if flagged else None, "precision_ci": wilson(hit, len(flagged)),
            "recall": round(hit / len(positives), 3) if positives else None, "recall_ci": wilson(hit, len(positives)),
            "unscored": sum(1 for i in ids if scores.get(i) is None), "by_label": per_label,
        }
    return out


def _ci(value: float | None, ci: tuple[float, float] | None) -> str:
    return "n/a" if value is None else f"{value:.2f} ({ci[0]:.2f}-{ci[1]:.2f})" if ci else f"{value:.2f}"


def metrics_tables(metrics: dict[str, Any]) -> list[str]:
    lines = ["| language | pairs | not supporting | flagged | precision (95 % CI) | recall (95 % CI) |", "|---|---:|---:|---:|---|---|"]
    for lang, m in metrics.items():
        lines.append(f"| {lang} | {m['pairs']} | {m['not_supporting']} | {m['flagged']} | "
                     f"{_ci(m['precision'], m['precision_ci'])} | {_ci(m['recall'], m['recall_ci'])} |")
    lines += ["", "| language | " + " | ".join(f"{label} flagged" for label in LABELS) + " |", "|---|" + "---:|" * len(LABELS)]
    for lang, m in metrics.items():
        cells = []
        for label in LABELS:
            row = m["by_label"].get(label)
            cells.append("-" if row is None else f"{row['flagged']}/{row['pairs']} ({row['ci'][0]:.2f}-{row['ci'][1]:.2f})")
        lines.append(f"| {lang} | " + " | ".join(cells) + " |")
    return lines


def kappa(a: list[str], b: list[str]) -> float | None:
    """Cohen's kappa of two labellings of the same pairs (None: nothing to compare, or no variance)."""
    n = len(a)
    if n == 0:
        return None
    observed = sum(1 for x, y in zip(a, b) if x == y) / n
    ca, cb = Counter(a), Counter(b)
    expected = sum(ca[k] * cb[k] for k in set(ca) | set(cb)) / (n * n)
    return None if expected == 1 else round((observed - expected) / (1 - expected), 3)


def agreement(items: list[dict[str, Any]], first: dict[str, str], second: dict[str, str]) -> str:
    """Kappa over the labels and over supports / does not support, per language, and the disagreements."""
    lines = ["# Agreement of two labellings", "", "| language | pairs | same label | kappa (labels) | same verdict | kappa (supports or not) |",
             "|---|---:|---:|---:|---:|---:|"]
    for lang in ["all", *sorted({i.get("lang", "") for i in items})]:
        ids = [i["id"] for i in items if i["id"] in first and i["id"] in second and (lang == "all" or i.get("lang", "") == lang)]
        a, b = [first[i] for i in ids], [second[i] for i in ids]
        binary_a = ["no" if x in NOT_SUPPORTING else "yes" for x in a]
        binary_b = ["no" if x in NOT_SUPPORTING else "yes" for x in b]
        same = sum(1 for x, y in zip(a, b) if x == y)
        same_v = sum(1 for x, y in zip(binary_a, binary_b) if x == y)
        lines.append(f"| {lang} | {len(ids)} | {same} | {kappa(a, b)} | {same_v} | {kappa(binary_a, binary_b)} |")
    pairs = Counter((first[i["id"]], second[i["id"]]) for i in items if i["id"] in first and i["id"] in second)
    lines += ["", "Confusion (first -> second): " + ", ".join(f"{x}->{y}: {n}" for (x, y), n in sorted(pairs.items()) if x != y)]
    lines += ["", "Disagreements:"]
    for item in items:
        x, y = first.get(item["id"]), second.get(item["id"])
        if x and y and x != y:
            lines.append(f"- {item['id']} [{item.get('lang', '')}] {x} / {y}: {item['sentence'][:140]}")
    return "\n".join(lines) + "\n"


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
        if meta.get("method") == "judge":
            lines += ["", f"Flagging `unsupported` (below {JUDGE_FLAG}), per language and per label:", ""]
            lines += metrics_tables(judge_metrics(items, labels, scores))
            boot = section_bootstrap(items, labels, scores)
            lines += ["", "Intervals with whole sections resampled (pairs of a section are not independent):", "",
                      "| language | precision | recall |", "|---|---|---|"]
            for lang, row in boot.items():
                cells = ["n/a" if v is None else f"{v[0]:.2f}-{v[1]:.2f}" for v in (row["precision"], row["recall"])]
                lines.append(f"| {lang} | {cells[0]} | {cells[1]} |")
    return "\n".join(lines) + "\n"


# ----------------------------------------------------------------- regress
MAX_LOST_FLAGS = 3  # two runs of the same judge differed by one flag (docs/ENGINE_REWRITE.md A.9)


def flags(scores: dict[str, float | None]) -> set[str]:
    return {i for i, s in scores.items() if s is not None and s < JUDGE_FLAG}


def regressions(
    items: list[dict[str, Any]], labels: dict[str, str], now: dict[str, float | None], before: dict[str, float | None],
) -> list[str]:
    """What moved between the recorded verdicts `before` and `now` on the same
    pairs (a paired comparison: the only noise is the gateway's run-to-run
    variation): pairs left unscored; any new flag on a `supports` pair; per
    language and in all, a net loss of `MAX_LOST_FLAGS` or more correct flags.
    Each finding names the pairs that flipped. A better judge never fails."""
    out = []
    unscored = sorted(i for i in labels if now.get(i) is None)
    if unscored:
        out.append(f"{len(unscored)} pair(s) without a verdict now (a failed request?): {', '.join(unscored[:10])}")
    now_flags, before_flags = flags(now), flags(before)
    false_alarms = sorted(i for i in now_flags - before_flags if labels.get(i) == "supports")
    if false_alarms:
        out.append(f"new flag(s) on supported pairs: {', '.join(false_alarms)}")
    positives = {i for i, label in labels.items() if label in NOT_SUPPORTING}
    for lang in ["all", *sorted({i.get("lang", "") for i in items})]:
        ids = {i["id"] for i in items if lang == "all" or i.get("lang", "") == lang} & positives
        lost, gained = sorted(ids & before_flags - now_flags), sorted(ids & now_flags - before_flags)
        if len(lost) - len(gained) >= MAX_LOST_FLAGS:
            out.append(f"{lang}: {len(ids & now_flags)} correct flags now, {len(ids & before_flags)} recorded; "
                       f"lost {', '.join(lost)}" + (f"; gained {', '.join(gained)}" if gained else ""))
    return out


def mcnemar(a: set[str], b: set[str], ids: set[str]) -> tuple[int, int, float]:
    """Paired comparison of two flaggers on the same pairs `ids`: (only a, only
    b, exact two-sided p of the binomial test on the discordant pairs)."""
    only_a, only_b = len((a - b) & ids), len((b - a) & ids)
    n, k = only_a + only_b, min(only_a, only_b)
    if n == 0:
        return 0, 0, 1.0
    from math import comb  # noqa: PLC0415

    p = min(1.0, 2 * sum(comb(n, i) for i in range(k + 1)) / 2**n)
    return only_a, only_b, round(p, 3)


def section_bootstrap(
    items: list[dict[str, Any]], labels: dict[str, str], scores: dict[str, float | None], *, rounds: int = 2000, seed: int = 371,
) -> dict[str, dict[str, tuple[float, float] | None]]:
    """95 % percentile intervals of precision and recall per language when whole
    sections are resampled: pairs of one section share excerpts and a judge
    request, so they are not independent (the Wilson interval assumes they are)."""
    rng = random.Random(seed)
    flagged = flags(scores)
    out: dict[str, dict[str, tuple[float, float] | None]] = {}
    for lang in ["all", *sorted({i.get("lang", "") for i in items})]:
        by_section: dict[str, list[str]] = defaultdict(list)
        for item in items:
            if item["id"] in labels and (lang == "all" or item.get("lang", "") == lang):
                by_section[item["section"]].append(item["id"])
        sections = sorted(by_section)
        precisions, recalls = [], []
        for _ in range(rounds):
            ids = [i for s in (rng.choice(sections) for _ in sections) for i in by_section[s]]
            pos = [i for i in ids if labels[i] in NOT_SUPPORTING]
            flag = [i for i in ids if i in flagged]
            hit = sum(1 for i in pos if i in flagged)
            if flag:
                precisions.append(hit / len(flag))
            if pos:
                recalls.append(hit / len(pos))

        def interval(values: list[float]) -> tuple[float, float] | None:
            if not values:
                return None
            values.sort()
            return round(values[int(0.025 * len(values))], 3), round(values[int(0.975 * len(values)) - 1], 3)

        out[lang] = {"precision": interval(precisions), "recall": interval(recalls)}
    return out


# -------------------------------------------------------------------- main
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    s = sub.add_parser("sample", help="cited (sentence, excerpt) pairs of a finished run")
    s.add_argument("run")
    s.add_argument("--kb", default=None, help="the run's knowledge-base directory (excerpts of keys the writer was not shown)")
    s.add_argument("--n", type=int, default=0, help="a random sample of this many pairs (0: all)")
    s.add_argument("--seed", type=int, default=354)
    s.add_argument("--tag", default="", help="a name for the run: prefixes the pair ids and sections")
    s.add_argument("--lang", default="", help="the book language (default: the run's book_structure.json)")
    s.add_argument("--text", choices=("final", "draft"), default="final",
                   help="the finished sections, or the writer's drafts (before the review loop and its check)")
    s.add_argument("--out", required=True)
    pk = sub.add_parser("pick", help="a seeded sample per language, spread over the runs")
    pk.add_argument("items", nargs="+")
    pk.add_argument("--per-lang", type=int, required=True)
    pk.add_argument("--seed", type=int, default=371)
    pk.add_argument("--out", required=True)
    sh = sub.add_parser("sheet", help="the pairs as a text sheet for labelling")
    sh.add_argument("items")
    sh.add_argument("--window", type=int, default=700)
    sh.add_argument("--grouped", action="store_true", help="per section, each excerpt once (whole)")
    sh.add_argument("--csv", default=None, help="write a spreadsheet with an empty label column instead")
    ag = sub.add_parser("agree", help="agreement of two labellings")
    ag.add_argument("items")
    ag.add_argument("--labels", nargs=2, required=True)
    sc = sub.add_parser("score", help="a detector's support score per pair")
    sc.add_argument("items")
    sc.add_argument("--method", choices=("judge", "rerank", "embed"), required=True)
    sc.add_argument("--model", default=None)
    sc.add_argument("--effort", default=None, help="the judge's reasoning effort")
    sc.add_argument("--concurrency", type=int, default=3, help="parallel requests (the e-INFRA key allows ~4 in total)")
    sc.add_argument("--fake-llm", action="store_true", help="smoke-test the harness against the fake LLM")
    sc.add_argument("--excerpt", choices=("excerpt", "page"), default="excerpt", help="what the judge reads: the excerpt or the whole page")
    sc.add_argument("--out", required=True)
    r = sub.add_parser("report", help="label rates and detector precision/recall")
    r.add_argument("items")
    r.add_argument("--labels", required=True)
    r.add_argument("--scores", nargs="*", default=[])
    rg = sub.add_parser("regress", help="fail when the judge's numbers on the labelled set moved")
    rg.add_argument("items")
    rg.add_argument("--labels", required=True)
    rg.add_argument("--expect", required=True)
    rg.add_argument("--record", action="store_true", help="write the numbers as the expected ones")
    rg.add_argument("--model", default=None)
    rg.add_argument("--effort", default=None)
    rg.add_argument("--concurrency", type=int, default=3)
    rg.add_argument("--fake-llm", action="store_true")
    args = parser.parse_args(argv)

    if args.command == "sample":
        kb = Path(args.kb).expanduser() if args.kb else None
        items = sample(collect(Path(args.run).expanduser(), kb, tag=args.tag, lang=args.lang, text=args.text), args.n, args.seed)
        write_jsonl(Path(args.out), items)
        print(f"[citation bench] {len(items)} pair(s) in {len({i['section'] for i in items})} section(s) -> {args.out}")
        return 0
    if args.command == "pick":
        pool = [row for path in args.items for row in read_jsonl(Path(path))]
        chosen = pick(pool, args.per_lang, args.seed)
        write_jsonl(Path(args.out), chosen)
        print(f"[citation bench] {len(chosen)} pair(s): {dict(Counter(i.get('lang', '') for i in chosen))} -> {args.out}")
        return 0
    items = read_jsonl(Path(args.items))
    if args.command == "sheet":
        if args.csv:
            write_csv(Path(args.csv), items)
            print(f"[citation bench] {len(items)} pair(s) -> {args.csv}")
        else:
            print(grouped_sheet(items) if args.grouped else sheet(items, args.window))
        return 0
    if args.command == "agree":
        print(agreement(items, read_labels(Path(args.labels[0])), read_labels(Path(args.labels[1]))))
        return 0
    if args.command == "score":
        rows, cost = asyncio.run(score(items, args.method, model=args.model, effort=args.effort, fake=args.fake_llm,
                                       concurrency=args.concurrency, excerpt=args.excerpt))
        write_jsonl(Path(args.out), [cost, *rows])
        print(f"[citation bench] {json.dumps(cost)}")
        return 0
    labels = read_labels(Path(args.labels))
    if args.command == "regress":
        rows, cost = asyncio.run(score(items, "judge", model=args.model, effort=args.effort, fake=args.fake_llm, concurrency=args.concurrency))
        now = {r["id"]: r.get("score") for r in rows}
        metrics = judge_metrics(items, labels, now)
        print("\n".join(metrics_tables(metrics)))
        expect = Path(args.expect)
        if args.record:
            record = {"judge": cost, "metrics": metrics, "verdicts": {r["id"]: r.get("verdict") for r in rows}}
            expect.write_text(json.dumps(record, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
            print(f"[citation bench] recorded -> {expect}")
            return 0
        recorded = json.loads(expect.read_text(encoding="utf-8"))
        verdicts = recorded.get("verdicts") if isinstance(recorded.get("verdicts"), dict) else {}
        uncovered = sorted(set(labels) - set(verdicts))
        if uncovered:
            raise SystemExit(f"{expect} records no verdicts for {len(uncovered)} labelled pair(s) ({', '.join(uncovered[:5])}): "
                             "re-record it with --record")
        before = {i: JUDGE_SCORES.get(v) if v else None for i, v in verdicts.items()}
        moved = regressions(items, labels, now, before)
        if moved:
            print("\n!!! CITATION CHECK REGRESSION: the judge on the labelled set lost against its recorded verdicts !!!", file=sys.stderr)
            for line in moved:
                print(f"!!! {line}", file=sys.stderr)
            return 1
        print(f"[citation bench] no regression ({cost['model']}, {cost['requests']} requests)")
        return 0
    print(report(items, labels, [Path(p) for p in args.scores]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
