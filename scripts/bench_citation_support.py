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
        `--prompt-root DIR`: the judge reads `DIR/book/citation_support.md`
        instead of the engine's prompt (a variant measured without editing it).
        The gateway's key is shared: the first 429 waits a minute and sends the
        request once more, a second one stops the run and writes nothing.
    compare items.jsonl --labels labels.jsonl --baseline today.jsonl --scores a.jsonl ... [--split holdout.json --part held|dev]
        Judge configurations side by side, per language, flagging `unsupported`
        and flagging `unsupported` or `partial`: precision and recall with
        their intervals (recall also with whole sections resampled), how many
        verdicts are `partial` and how many of those are truly supported,
        tokens and seconds per pair, and McNemar tests against the baseline
        flagging `unsupported` (catches gained/lost, false alarms added/removed).
        `--split`: only the held-out pairs of a split file, or the others.
    holdout items.jsonl [--seed 461] --out holdout.json
        The held-out third: per language, whole excerpt clusters of at most 10
        pairs, shuffled with the seed, until the language has 30 pairs.
    combine a.jsonl b.jsonl --out both.jsonl
        Judges that must all pass a pair: the lowest score per pair.
    cascade stage1.jsonl stage2.jsonl [--stage2-flags unsupported] [--also-when c.jsonl] --out two-stage.jsonl
        A two-stage check from stored verdicts: stage 1's `unsupported` is
        flagged, its `supported` passes, its `partial` goes to stage 2 (with
        `--also-when`, so do the `supported` pairs judge c does not call
        `supported`), which flags on `unsupported` or `partial` (default).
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
import dataclasses
from dataclasses import dataclass
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import httpx  # noqa: E402
import numpy as np  # noqa: E402

from engine.agents.base import Agent  # noqa: E402
from engine.assemble.citations import CitationIndex  # noqa: E402
from engine.config import llm_settings_from_env  # noqa: E402
from engine.events import MemorySink  # noqa: E402
from engine.llm.client import LLMClient  # noqa: E402
from engine.llm.usage import UsageLedger  # noqa: E402
from engine.config import citation_check_settings_from_env  # noqa: E402
from engine.pipeline.support import (  # noqa: E402
    CITATION_SUPPORT, CitedPair, CitedSentence, Excerpts, SupportCheck, cited_pairs, judge_support,
)
from engine.prompts import load_prompt, render  # noqa: E402
from engine.retrieval.context import best_window  # noqa: E402
from engine.retrieval.dense import RemoteEmbeddings  # noqa: E402
from engine.retrieval.ids import parse_kb_key  # noqa: E402
from engine.retrieval.kb import KnowledgeBase  # noqa: E402
from engine.retrieval.rerank import RemoteReranker, RerankFailed, RerankUnavailable  # noqa: E402
from engine.llm.retry import retry_after_seconds  # noqa: E402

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


class Throttled(Exception):
    """The gateway answered 429 a second time: the run stops (the key is shared)."""


class ThrottleGuard(httpx.AsyncBaseTransport):
    """The shared key's rule for a benchmark: a 429 pauses every request of the
    run for `wait_s` (or the gateway's longer `Retry-After` / reset hint), then
    the throttled request is sent once more; a second 429 - another episode, or
    the retried request throttled again - stops the run: every request after it
    fails at once, and `score` exits. A 429 arriving while a pause is on counts
    as that pause's episode. The client's own 429 retries
    would otherwise hammer a key other runs share."""

    def __init__(self, inner: httpx.AsyncBaseTransport, *, wait_s: float = 60.0) -> None:
        self.inner, self.wait_s = inner, wait_s
        self.throttled = 0
        self.stopped = False
        self._open = asyncio.Event()
        self._open.set()

    def _stop(self) -> Throttled:
        self.stopped = True
        self._open.set()
        return Throttled("a second 429")

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        await request.aread()
        retried = False
        while True:
            await self._open.wait()
            if self.stopped:
                raise Throttled("stopped after a second 429")
            response = await self.inner.handle_async_request(request)
            if response.status_code != 429:
                return response
            await response.aread()
            hint = retry_after_seconds(response=response)
            await response.aclose()
            if retried:
                self.throttled += 1
                raise self._stop()
            retried = True
            if not self._open.is_set():
                continue  # another request is already pausing the run: wait for it, then retry once
            self.throttled += 1
            if self.throttled >= 2:
                raise self._stop()
            wait = max(self.wait_s, hint or 0.0)
            print(f"[citation bench] 429: pausing every request {wait:.0f} s, then retrying once", file=sys.stderr)
            self._open.clear()
            try:
                await asyncio.sleep(wait)
            finally:
                if not self.stopped:
                    self._open.set()

    async def aclose(self) -> None:
        await self.inner.aclose()


@contextlib.contextmanager
def _fake_llm(fake: bool):
    """The fake LLM's transport, or the real one behind the throttle guard."""
    if not fake:
        yield ThrottleGuard(httpx.AsyncHTTPTransport())
        return
    sys.path.insert(0, str(REPO_ROOT / "tests" / "engine"))
    from fake_llm import FakeLLM  # noqa: PLC0415

    yield FakeLLM().transport()


@dataclass(frozen=True)
class _JudgeFrom(Agent):
    """The citation check's judge with its prompt read from another pack root
    (`<root>/book/citation_support.md`): a prompt variant measured without
    editing the engine's."""

    root: str = ""

    def messages(self, values: Any) -> list[dict[str, str]]:
        return render(self.prompt_id, values, root=self.root)


def judge_agent(prompt_root: str | None) -> Agent | None:
    if not prompt_root:
        return None
    root = str(Path(prompt_root).expanduser().resolve())
    load_prompt(CITATION_SUPPORT.prompt_id, root)  # fails now, not per section
    if CITATION_SUPPORT.text_fields:  # `messages` below renders the prompt only: no language closing
        raise SystemExit("--prompt-root: the citation judge checks an output language now; extend _JudgeFrom first")
    return _JudgeFrom(**{f.name: getattr(CITATION_SUPPORT, f.name) for f in dataclasses.fields(CITATION_SUPPORT)}, root=root)


async def score(items: list[dict[str, Any]], method: str, *, model: str | None, effort: str | None, fake: bool,
                concurrency: int, excerpt: str = "excerpt", prompt_root: str | None = None,
                second: dict[str, Any] | None = None,
                ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Scores per pair and the run's cost record. `second`: the engine's two-stage check (issue #461),
    `{"model", "effort", "max_tokens"}` of stage 2, which judges the pairs stage 1 calls `partial`; a
    row's verdict is then the check's (`SupportCheck.verdict`), with stage 1's in `first` and `detail`
    for a flagged missing detail."""
    env = dict(os.environ)
    # The shared key: a throttled or unavailable gateway is not retried for the client's default 10 minutes.
    env.setdefault("AUTOGENBOOK_LLM_RETRY_BUDGET_S", "120")
    if fake:
        env.update(AUTOGENBOOK_LLM_BASE_URL="http://fake.local/v1", AUTOGENBOOK_LLM_API_KEY="fake")
    agent = judge_agent(prompt_root)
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
                    pairs = [_pair(i, excerpt) for i in group]
                    check = None
                    async with gate:
                        try:
                            if second is not None:
                                if agent is not None:
                                    raise SystemExit("--prompt-root and the two-stage check do not combine")
                                check = SupportCheck(model=model, reasoning_effort=effort, second_model=second["model"],
                                                     second_effort=second.get("effort"), second_max_tokens=second.get("max_tokens"))
                                verdicts = await check.judge_pairs(llm, pairs, node_key=section)
                            else:
                                verdicts = await judge_support(llm, pairs, model=model, reasoning_effort=effort, node_key=section, agent=agent)
                        except Exception as exc:  # noqa: BLE001 - one failed section is a row of misses, not a lost run
                            print(f"[citation bench] section {section}: {type(exc).__name__}: {exc}", file=sys.stderr)
                            verdicts = [None] * len(group)
                    for item, pair, verdict in zip(group, pairs, verdicts):
                        row = {"id": item["id"], "score": JUDGE_SCORES[verdict.verdict] if verdict else None,
                               "verdict": verdict.verdict if verdict else None, "reason": verdict.reason if verdict else ""}
                        if check is not None:
                            first = check.first_verdict(pair)
                            row.update(first=first.verdict if first else None, detail=check.missing_detail(pair))
                        rows.append(row)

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
    # An effort the endpoint refused is dropped by the client: the run then measured no effort at all.
    refused = sorted(e for _m, e in llm._no_reasoning_effort)
    if isinstance(transport, ThrottleGuard) and transport.stopped:
        raise SystemExit("[citation bench] the gateway answered 429 twice: stopped (the key is shared); nothing written")
    totals = ledger.totals()
    cost = {"method": method, "model": model or llm.settings.model, "effort": effort, "excerpt": excerpt,
            "pairs": len(items), "sections": len({i["section"] for i in items}),
            "requests": ledger.request_count, "total_tokens": totals.get("total_tokens", 0),
            "seconds": round(time.perf_counter() - t0, 1), "concurrency": concurrency}
    if prompt_root:
        cost["prompt"] = str(Path(prompt_root).expanduser())
    if second is not None:
        cost["second"] = dict(second)
    if refused:
        cost["effort_refused"] = refused
        print(f"[citation bench] the endpoint refused reasoning effort {', '.join(refused)}: sent without it", file=sys.stderr)
    if isinstance(transport, ThrottleGuard) and transport.throttled:
        cost["throttled"] = transport.throttled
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
    return round(max(0.0, centre - half), 6), round(min(1.0, centre + half), 6)  # rounded only when shown


def judge_metrics(
    items: list[dict[str, Any]], labels: dict[str, str], scores: dict[str, float | None], *, flag_below: float = JUDGE_FLAG,
) -> dict[str, Any]:
    """Per language (and `all`): pairs, flagged (score below `flag_below`: `JUDGE_FLAG` the engine check),
    precision and recall of flagging a pair that does not support its
    sentence, each with its 95 % Wilson interval, and per label how many of
    its pairs were flagged. A pair without a score is not flagged."""
    out: dict[str, Any] = {}
    for lang in ["all", *sorted({i.get("lang", "") for i in items if i["id"] in labels})]:
        ids = [i["id"] for i in items if i["id"] in labels and (lang == "all" or i.get("lang", "") == lang)]
        flagged = {i for i in ids if scores.get(i) is not None and scores[i] < flag_below}
        positives = {i for i in ids if labels[i] in NOT_SUPPORTING}
        hit = len(flagged & positives)
        per_label = {}
        for label in LABELS:
            of = [i for i in ids if labels[i] == label]
            if of:
                n_flag = sum(1 for i in of if i in flagged)
                per_label[label] = {"pairs": len(of), "flagged": n_flag, "rate": round(n_flag / len(of), 6), "ci": wilson(n_flag, len(of))}
        out[lang] = {
            "pairs": len(ids), "not_supporting": len(positives), "flagged": len(flagged), "true_flags": hit,
            "precision": round(hit / len(flagged), 6) if flagged else None, "precision_ci": wilson(hit, len(flagged)),
            "recall": round(hit / len(positives), 6) if positives else None, "recall_ci": wilson(hit, len(positives)),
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


def flags(scores: dict[str, float | None], below: float = JUDGE_FLAG) -> set[str]:
    return {i for i, s in scores.items() if s is not None and s < below}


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
    return only_a, only_b, round(p, 6)


def section_bootstrap(
    items: list[dict[str, Any]], labels: dict[str, str], scores: dict[str, float | None], *, rounds: int = 2000, seed: int = 371,
    flag_below: float = JUDGE_FLAG,
) -> dict[str, dict[str, tuple[float, float] | None]]:
    """95 % percentile intervals of precision and recall per language when whole
    sections are resampled: pairs of one section share excerpts and a judge
    request, so they are not independent (the Wilson interval assumes they are)."""
    rng = random.Random(seed)
    flagged = flags(scores, flag_below)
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
            return round(values[int(0.025 * len(values))], 6), round(values[int(0.975 * len(values)) - 1], 6)

        out[lang] = {"precision": interval(precisions), "recall": interval(recalls)}
    return out


# ----------------------------------------------------------------- compare
RULES = {"unsupported": JUDGE_FLAG, "unsupported or partial": 0.75}


def read_scores(path: Path) -> tuple[dict[str, Any], dict[str, float | None], dict[str, str | None]]:
    """A score file's cost record, its scores and its verdicts by pair id."""
    rows = read_jsonl(path)
    meta = rows[0] if rows and "method" in rows[0] else {}
    return meta, {r["id"]: r.get("score") for r in rows if "id" in r}, {r["id"]: r.get("verdict") for r in rows if "id" in r}


def combine(files: list[Path]) -> list[dict[str, Any]]:
    """Judges that must all pass a pair: per pair the lowest score (a pair one
    of them did not score has none), the verdicts joined; the cost record sums
    the judges' requests, tokens and seconds (they run one after the other)."""
    loaded = [read_scores(f) for f in files]
    metas = [m for m, _s, _v in loaded]
    ids = list(dict.fromkeys(i for _m, scores, _v in loaded for i in scores))
    meta = {"method": "judge", "model": " & ".join(str(m.get("model")) for m in metas),
            "effort": " & ".join(str(m.get("effort")) for m in metas), "combined": [f.name for f in files],
            "pairs": metas[0].get("pairs"), "sections": metas[0].get("sections"),
            **{k: sum(m.get(k) or 0 for m in metas) for k in ("requests", "total_tokens", "seconds")}}
    rows = [meta]
    for i in ids:
        values = [scores.get(i) for _m, scores, _v in loaded]
        verdicts = [verdicts.get(i) for _m, _s, verdicts in loaded]
        low = None if any(v is None for v in values) else min(values)
        verdict = next((v for v, s in zip(verdicts, values) if s == low), None) if low is not None else None
        rows.append({"id": i, "score": low, "verdict": verdict, "verdicts": verdicts})
    return rows


def cascade(stage1: Path, stage2: Path, *, flags2: frozenset[str], also_when: Path | None = None) -> list[dict[str, Any]]:
    """A two-stage check, from two judges' stored verdicts: stage 1 flags
    `unsupported` and passes `supported`; its `partial` pairs (and, with
    `also_when`, the `supported` pairs that third judge does not call
    `supported`) go to stage 2, which flags them when its verdict is in
    `flags2`. Scores are 0 (flagged) or 1. The cost record is stage 1's, plus
    the stage-2 share of stage 2's tokens and seconds (stage 2 judging only
    that share, at its per-pair cost), plus the third judge's whole cost: an
    estimate (`estimated`), not a measurement."""
    meta1, _s1, v1 = read_scores(stage1)
    meta2, _s2, v2 = read_scores(stage2)
    meta3, v3 = ({}, {}) if also_when is None else (lambda m, _s, v: (m, v))(*read_scores(also_when))
    rows: list[dict[str, Any]] = []
    sent = 0
    for i, first in v1.items():
        second = first == "partial" or (first == "supported" and also_when is not None and v3.get(i) not in ("supported", None))
        if second:
            sent += 1
            verdict = v2.get(i)
            score = None if verdict is None else (0.0 if verdict in flags2 else 1.0)  # no stage-2 verdict: not flagged
        else:
            verdict = first
            score = None if first is None else (0.0 if first == "unsupported" else 1.0)
        rows.append({"id": i, "score": score, "verdict": verdict, "stage": 2 if second else 1})
    share = sent / max(1, len(v1))
    meta = {"method": "judge", "model": f"{meta1.get('model')} -> {meta2.get('model')}", "effort": f"{meta1.get('effort')} -> {meta2.get('effort')}",
            "cascade": {"stage1": stage1.name, "stage2": stage2.name, "also_when": also_when.name if also_when else None,
                        "stage2_flags": sorted(flags2), "stage2_share": round(share, 3)},
            "pairs": meta1.get("pairs"), "sections": meta1.get("sections"), "requests": meta1.get("requests"),
            # Not measured: stage 2's whole-set cost scaled by the share it would judge, and stage 1's requests
            # only. A slow stage-2 model pays per request more than per pair, so this is a lower bound.
            "estimated": True,
            **{k: round((meta1.get(k) or 0) + share * (meta2.get(k) or 0) + (meta3.get(k) or 0), 1) for k in ("total_tokens", "seconds")}}
    return [meta, *rows]


def compare(
    items: list[dict[str, Any]], labels: dict[str, str], baseline: Path, score_files: list[Path], *, title: str = "",
) -> str:
    """Judge configurations side by side, per language and flagging rule:
    flagged, precision and recall (95 % Wilson; recall also with whole
    sections resampled), the share of `partial` verdicts and how many of them
    are truly supported, tokens and seconds per pair, and paired McNemar tests
    against `baseline` flagging `unsupported` (today's check): correct flags
    gained / lost on the pairs that do not support their sentence, and false
    alarms added / removed on the supported ones."""
    _bmeta, base_scores, _bv = read_scores(baseline)
    base_flags = flags(base_scores)
    ids_all = [i["id"] for i in items if i["id"] in labels]
    langs = ["all", *sorted({i.get("lang", "") for i in items if i["id"] in labels})]
    lines = [f"# Judge configurations on the labelled set{': ' + title if title else ''}", "",
             f"{len(ids_all)} labelled pairs; baseline for the paired tests: {baseline.name}, flagging `unsupported`.", ""]
    head = ("| configuration | rule | language | flagged | precision (95 % CI) | recall (95 % CI) | recall, sections resampled "
            "| partial (truly supported) | tokens/pair | s/pair | catches +/- (p) | false alarms +/- (p) |")
    lines += [head, "|---|---|---|---:|---|---|---|---|---:|---:|---|---|"]
    for path in score_files:
        meta, scores, verdicts = read_scores(path)
        pairs = meta.get("pairs") or len(scores) or 1
        name = path.stem
        per_pair = (f"{(meta.get('total_tokens') or 0) / pairs:.0f}", f"{(meta.get('seconds') or 0) / pairs:.2f}")
        for rule, below in RULES.items():
            metrics = judge_metrics(items, labels, scores, flag_below=below)
            boot = section_bootstrap(items, labels, scores, flag_below=below)
            now = flags(scores, below)
            for lang in langs:
                m = metrics.get(lang)
                if m is None:
                    continue
                ids = {i["id"] for i in items if i["id"] in labels and (lang == "all" or i.get("lang", "") == lang)}
                positives = {i for i in ids if labels[i] in NOT_SUPPORTING}
                supports = ids - positives
                gained, lost, p_catch = mcnemar(now, base_flags, positives)
                added, removed, p_alarm = mcnemar(now, base_flags, supports)
                partial = [i for i in ids if verdicts.get(i) == "partial"]
                true_partial = sum(1 for i in partial if labels[i] == "supports")
                r_boot = boot.get(lang, {}).get("recall")
                lines.append(
                    f"| {name} | {rule} | {lang} | {m['flagged']} | {_ci(m['precision'], m['precision_ci'])} | "
                    f"{_ci(m['recall'], m['recall_ci'])} | {'n/a' if r_boot is None else f'{r_boot[0]:.2f}-{r_boot[1]:.2f}'} | "
                    f"{len(partial)}/{len(ids)} ({true_partial}) | {per_pair[0]} | {per_pair[1]} | "
                    f"+{gained} -{lost} ({_p(p_catch)}) | +{added} -{removed} ({_p(p_alarm)}) |"
                )
        unscored = sum(1 for i in ids_all if scores.get(i) is None)
        if unscored:
            lines.append(f"| {name} | | | {unscored} pair(s) without a verdict (not flagged) | | | | | | | | |")
    return "\n".join(lines) + "\n"


def holdout(items: list[dict[str, Any]], *, seed: int = 461, per_lang: int = 30, max_cluster: int = 10, cap: int = 34) -> list[str]:
    """The held-out pairs: per language, the excerpt clusters (the pairs that
    cite the same excerpt text) of at most `max_cluster` pairs, shuffled with
    the seed, taken while the language holds fewer than `per_lang` pairs (a
    cluster that would pass `cap` is skipped). Whole clusters, so no excerpt
    is both held out and seen."""
    held: list[str] = []
    for lang in sorted({i.get("lang", "") for i in items}):
        clusters: dict[str, list[str]] = defaultdict(list)
        for item in items:
            if item.get("lang", "") == lang:
                clusters[hashlib.sha256(item["excerpt"].encode()).hexdigest()[:16]].append(item["id"])
        order = sorted(clusters)
        random.Random(seed).shuffle(order)
        taken: list[str] = []
        for name in order:
            if len(taken) >= per_lang:
                break
            if len(clusters[name]) > max_cluster or len(taken) + len(clusters[name]) > cap:
                continue
            taken += clusters[name]
        held += taken
    return sorted(held)


def _p(value: float) -> str:
    return "<0.001" if value < 0.001 else f"{value:.3f}"


def select(items: list[dict[str, Any]], split: Path | None, part: str) -> list[dict[str, Any]]:
    """The pairs of a split file's `ids` (`held`), the others (`dev`) or all."""
    if split is None or part == "all":
        return items
    held = set(json.loads(split.read_text(encoding="utf-8"))["ids"])
    missing = held - {i["id"] for i in items}
    if missing:
        print(f"[citation bench] {len(missing)} id(s) of {split.name} are not among the pairs", file=sys.stderr)
    return [i for i in items if (i["id"] in held) == (part == "held")]


def rule_of(args: argparse.Namespace) -> tuple[str | None, str | None, dict[str, Any] | None]:
    """(stage-1 model, its effort, stage 2) of `--rule`: `engine` reads the check's settings as a run
    would (`engine.config.CitationCheckSettings`), `single` is one stage at `--model`/`--effort`."""
    if getattr(args, "rule", "single") != "engine":
        return args.model, args.effort, None
    settings = citation_check_settings_from_env(os.environ)
    second = ({"model": settings.second_model, "effort": settings.second_effort, "max_tokens": settings.second_max_tokens}
              if settings.two_stage else None)
    return args.model, args.effort or settings.effort, second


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
    sc.add_argument("--concurrency", type=int, default=2, help="parallel requests (the shared e-INFRA key allows 4 in total)")
    sc.add_argument("--fake-llm", action="store_true", help="smoke-test the harness against the fake LLM")
    sc.add_argument("--excerpt", choices=("excerpt", "page"), default="excerpt", help="what the judge reads: the excerpt or the whole page")
    sc.add_argument("--prompt-root", default=None, help="a prompt pack root with a variant book/citation_support.md for the judge")
    sc.add_argument("--rule", choices=("single", "engine"), default="single",
                    help="judge: one stage at --effort (default), or the engine's check as configured (AUTOGENBOOK_CITATION_CHECK_*)")
    sc.add_argument("--out", required=True)
    r = sub.add_parser("report", help="label rates and detector precision/recall")
    r.add_argument("items")
    r.add_argument("--labels", required=True)
    r.add_argument("--scores", nargs="*", default=[])
    cp = sub.add_parser("compare", help="judge configurations side by side, with paired tests against a baseline")
    cp.add_argument("items")
    cp.add_argument("--labels", required=True)
    cp.add_argument("--baseline", required=True, help="the score file of today's check")
    cp.add_argument("--scores", nargs="+", required=True)
    cp.add_argument("--split", default=None, help="a split file (`ids`: the held-out pairs)")
    cp.add_argument("--part", choices=("all", "held", "dev"), default="all")
    cs = sub.add_parser("cascade", help="a two-stage check from two judges' stored verdicts")
    cs.add_argument("stage1")
    cs.add_argument("stage2")
    cs.add_argument("--stage2-flags", choices=("unsupported", "unsupported,partial"), default="unsupported,partial")
    cs.add_argument("--also-when", default=None, help="a third judge's scores: its non-`supported` pairs stage 1 passes go to stage 2 too")
    cs.add_argument("--out", required=True)
    ho = sub.add_parser("holdout", help="the held-out third: whole excerpt clusters per language")
    ho.add_argument("items")
    ho.add_argument("--seed", type=int, default=461)
    ho.add_argument("--out", required=True)
    cb = sub.add_parser("combine", help="judges that must all pass a pair: the lowest score per pair")
    cb.add_argument("scores", nargs="+")
    cb.add_argument("--out", required=True)
    rg = sub.add_parser("regress", help="fail when the judge's numbers on the labelled set moved")
    rg.add_argument("items")
    rg.add_argument("--labels", required=True)
    rg.add_argument("--expect", required=True)
    rg.add_argument("--record", action="store_true", help="write the numbers as the expected ones")
    rg.add_argument("--model", default=None)
    rg.add_argument("--effort", default=None, help="with --rule single: the judge's effort")
    rg.add_argument("--rule", choices=("single", "engine"), default="engine",
                    help="the engine's check as configured (default), or one stage at --effort")
    rg.add_argument("--concurrency", type=int, default=2)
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
    if args.command == "cascade":
        rows = cascade(Path(args.stage1), Path(args.stage2), flags2=frozenset(args.stage2_flags.split(",")),
                       also_when=Path(args.also_when) if args.also_when else None)
        write_jsonl(Path(args.out), rows)
        print(f"[citation bench] {len(rows) - 1} pair(s), {rows[0]['cascade']['stage2_share']:.0%} to stage 2 -> {args.out}")
        return 0
    if args.command == "combine":
        rows = combine([Path(p) for p in args.scores])
        write_jsonl(Path(args.out), rows)
        print(f"[citation bench] {len(rows) - 1} pair(s), the lowest of {len(args.scores)} judges -> {args.out}")
        return 0
    items = read_jsonl(Path(args.items))
    if args.command == "sheet":
        if args.csv:
            write_csv(Path(args.csv), items)
            print(f"[citation bench] {len(items)} pair(s) -> {args.csv}")
        else:
            print(grouped_sheet(items) if args.grouped else sheet(items, args.window))
        return 0
    if args.command == "holdout":
        held = holdout(items, seed=args.seed)
        method = ("per language: the excerpt clusters (pairs citing the same excerpt text) of at most 10 pairs, shuffled with "
                  "the seed, taken while the language holds fewer than 30 pairs (a cluster that would pass 34 is skipped)")
        Path(args.out).write_text(json.dumps({"seed": args.seed, "method": method, "ids": held}, indent=1) + "\n", encoding="utf-8")
        print(f"[citation bench] {len(held)} held-out pair(s) -> {args.out}")
        return 0
    if args.command == "agree":
        print(agreement(items, read_labels(Path(args.labels[0])), read_labels(Path(args.labels[1]))))
        return 0
    if args.command == "score":
        model, effort, second = rule_of(args)
        rows, cost = asyncio.run(score(items, args.method, model=model, effort=effort, fake=args.fake_llm, second=second,
                                       concurrency=args.concurrency, excerpt=args.excerpt, prompt_root=args.prompt_root))
        write_jsonl(Path(args.out), [cost, *rows])
        print(f"[citation bench] {json.dumps(cost)}")
        return 0
    labels = read_labels(Path(args.labels))
    if args.command == "compare":
        if bool(args.split) != (args.part != "all"):
            parser.error("compare: --split and --part held|dev go together")
        chosen = select(items, Path(args.split) if args.split else None, args.part)
        title = "" if args.part == "all" else f"the {'held-out' if args.part == 'held' else 'development'} pairs"
        print(compare(chosen, labels, Path(args.baseline), [Path(p) for p in args.scores], title=title))
        return 0
    if args.command == "regress":
        model, effort, second = rule_of(args)
        rows, cost = asyncio.run(score(items, "judge", model=model, effort=effort, fake=args.fake_llm, concurrency=args.concurrency,
                                       second=second))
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
