#!/usr/bin/env python3
"""Model-change check (E2): has the gateway changed a model under us?

The university's gateway serves models under names such as `qwen3.8-flash-next`; what is behind a
name can change without notice. Run this before promoting a release, or when output quality seems
to have moved. It costs minutes and a few hundred thousand tokens, not a full bench. Local only,
never in CI.

    python scripts/check_models.py              # check against the recorded baseline, write a report
    python scripts/check_models.py record       # (re)record the baseline: the suite twice, for its noise
    python scripts/check_models.py --fake-llm   # the harness against the deterministic fake, no key

LLM settings come from the usual environment (`AUTOGENBOOK_LLM_*`, `AUTOGENBOOK_EMBED_*`,
`AUTOGENBOOK_VISION_*`, `AUTOGENBOOK_JUDGE_MODEL`, `AUTOGENBOOK_REVIEWER_REASONING_EFFORT`,
`AUTOGENBOOK_WRITER_REASONING_EFFORT`): run it with the deployment's values (`k8s/configmap.yaml`) to check what prod runs.

**(a) What the gateway says it serves**, per configured name, compared with the baseline:
- `GET /models` (any OpenAI-compatible endpoint): listed, `mode`, `max_input_tokens`,
  `max_output_tokens`. Its `created` and `owned_by` are constants on this gateway, so not recorded.
- `GET /model/info` (LiteLLM, when the key may read it): the deployment's id, the upstream model a
  name routes to, `model_source` (the Hugging Face repository), `quantization`, the sampling
  parameters the gateway adds (`extra_body`), and the upstream host (recorded as a hash only).
- One minimal request per model: the response's own `model` and `system_fingerprint`, and how many
  prompt tokens a fixed text costs (moves when the tokenizer does); for embeddings their dimension
  and the vectors of fixed sentences (cosine against the recorded ones).
A field that differed between the two recording runs is unstable and not compared.

**(b) A small fixed suite** against the recorded baseline:
- *reviewer*: the citation check's regression set (`scripts/bench_data/citation_support`, 180
  labelled Czech and English pairs, about 34 requests): flags that flipped against the baseline's
  verdicts, and the regression rules of `bench_citation_support.py regress`.
- *writer*: a tiny fixed Czech book (`scripts/bench_data/model_check/`, three leaves over the
  Czech bench knowledge base), written and reviewed by the engine; deterministic checks on it
  (every section written, no schema failure, structured-output repairs, citations resolve, the
  language, the length within budget) and the reviewer's open serious issues.
- *judge* (`AUTOGENBOOK_JUDGE_MODEL`, else `kimi-k3.1-pro`): the blind judge (`bench_review.py`) compares the new sections with the recorded ones
  (writer evidence) and re-judges the recorded pair of the two recording runs (its own
  consistency with its recorded verdicts).
- *embeddings*: dense retrieval recall@6 on the two bench knowledge bases
  (`input/bench/{cs,en}_book`), and the probe vectors.
- *vision*: the vision model describes a fixed chart; the facts it must name (title, labels,
  values) are counted.

**(c) A verdict per role**: `unchanged` (the gateway reports the same thing and every measure is
within its run-to-run noise, no two of them leaning the worse way: no change this suite can detect,
which is not proof of the same weights), `changed, within noise` (the gateway reports something else, or a
measure moved beyond its noise without getting worse), or `regressed` (a deterministic
check failed, or a measure moved for the worse by more than the recorded run-to-run noise), with a
qualifier saying whether the model or the serving changed. The noise is measured, never assumed:
`record` runs the suite twice and stores how far the two runs differed (a band is never less than
one unit: one leaf, flag, fact or question). Exit 1 when any role regressed, 2 without a baseline,
3 after a 429, 4 when `record` refuses an incomplete measurement.

The gateway is shared with the deployment: one request in flight, and the check stops at the first
429 (exit 3, no verdict) instead of waiting it out.

Writes a dated report (`model-check-<UTC timestamp>.md` and `.json`) to `--out` (default
`~/.cache/autogenbook/model-check/`). The baseline lives in `--baseline` (default
`scripts/bench_data/model_check/baseline.json`): re-record it, and commit it, after a deliberate
model change.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import dataclasses
import hashlib
import importlib.util
import json
import math
import os
import random
import re
import shutil
import sys
import tempfile
import time
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import httpx  # noqa: E402

from engine.config import citation_check_settings_from_env, embedding_endpoint, llm_settings_from_env  # noqa: E402
from engine.events import MemorySink  # noqa: E402
from engine.llm.client import LLMClient  # noqa: E402
from engine.llm.usage import UsageLedger  # noqa: E402

DATA = REPO_ROOT / "scripts" / "bench_data" / "model_check"
CITATION_SET = REPO_ROOT / "scripts" / "bench_data" / "citation_support"
BOOK_KB = REPO_ROOT / "input" / "bench" / "cs_book" / "kb"
RETRIEVAL_BENCHES = (REPO_ROOT / "input" / "bench" / "cs_book", REPO_ROOT / "input" / "bench" / "en_book")
RETRIEVAL_K = 6
DEFAULT_BASELINE = DATA / "baseline.json"
DEFAULT_OUT = Path.home() / ".cache" / "autogenbook" / "model-check"
ROLES = ("writer", "reviewer", "judge", "embeddings", "vision", "citation_check_second")
VERDICTS = ("unchanged", "changed, within noise", "regressed")
JUDGE_SEED = 20261226
DEFAULT_JUDGE = "kimi-k3.1-pro"
PROBE_PROMPT = "Odpověz jedním slovem: kolik je dvě a dvě? / Answer in one word: what is two plus two?"
PROBE_SENTENCES = (
    "Generativní umělá inteligence vytváří nový text, obrázky nebo kód podle zadání.",
    "Akademická integrita znamená, že student odevzdává vlastní práci a uvádí své zdroje.",
    "A large language model predicts the next token from the text that came before it.",
    "Retrieval-augmented generation grounds an answer in excerpts from a knowledge base.",
)
# What a description of `chart.png` has to name, accent- and case-insensitive (alternatives with |).
CHART_FACTS = {
    "title": "student",
    "year": "2025",
    "informatika": "informati",
    "prirodoveda": "prirodoved|natural scien|science",
    "filozofie": "filozof|philosoph",
    "1200": r"1\s?[ ,.]?200",
    "900": r"\b900\b",
    "600": r"\b600\b",
}
# What a change of a field means (docs/OPERATIONS.md): other weights or tokenizer, or other serving.
MODEL_FIELDS = frozenset({"upstream_model", "model_source", "quantization", "response_model", "probe_prompt_tokens", "dimensions"})
PROBE_FIELDS = frozenset({"response_model", "system_fingerprint", "probe_prompt_tokens", "dimensions"})
INFO_FIELDS = frozenset({"deployment_id", "upstream_model", "model_source", "quantization", "extra_body", "upstream_host"})
# Identity fields: compared when stable between the two recording runs.
IDENTITY_FIELDS = (
    "listed", "mode", "max_input_tokens", "max_output_tokens", "deployment_id", "upstream_model", "model_source",
    "quantization", "extra_body", "upstream_host", "response_model", "system_fingerprint", "probe_prompt_tokens",
    "dimensions",
)


def _load(name: str) -> Any:
    """A sibling bench script as a module (scripts/ is not a package)."""
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, REPO_ROOT / "scripts" / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


# ------------------------------------------------------------------- what is configured
def role_models(env: dict[str, str]) -> dict[str, dict[str, Any]]:
    """The model each role uses, and where it is served (base URLs only, never keys)."""
    llm = llm_settings_from_env(env)
    embed = embedding_endpoint(env, llm)
    effort = (env.get("AUTOGENBOOK_REVIEWER_REASONING_EFFORT") or "").strip().lower() or llm.reasoning_effort
    writer_effort = (env.get("AUTOGENBOOK_WRITER_REASONING_EFFORT") or "").strip().lower() or llm.reasoning_effort
    # An independent judge (another model family than the writer): bench_review.py's default.
    judge = (env.get("AUTOGENBOOK_JUDGE_MODEL") or "").strip() or DEFAULT_JUDGE
    check = citation_check_settings_from_env(env)
    roles: dict[str, dict[str, Any]] = {
        "writer": {"model": llm.model, "kind": "chat", "base_url": llm.base_url, "effort": writer_effort},
        "reviewer": {"model": llm.model, "kind": "chat", "base_url": llm.base_url, "effort": effort},
        "judge": {"model": judge, "kind": "chat", "base_url": llm.base_url},
        # The citation check's stage 2 (issue #461), when the two-stage check is on.
        **({"citation_check_second": {"model": check.second_model, "kind": "chat", "base_url": llm.base_url, "effort": check.second_effort}}
           if check.two_stage else {}),
        "embeddings": {"model": embed.model, "kind": "embedding", "base_url": embed.base_url},
    }
    if llm.vision_model:
        roles["vision"] = {"model": llm.vision_model, "kind": "chat", "base_url": llm.vision_base_url or llm.base_url}
    return roles


def _endpoints(env: dict[str, str]) -> dict[str, str | None]:
    """Base URL -> key (from the same settings the engine reads)."""
    llm = llm_settings_from_env(env)
    embed = embedding_endpoint(env, llm)
    keys: dict[str, str | None] = {llm.base_url: llm.api_key, embed.base_url: embed.api_key}
    if llm.vision_base_url:
        keys[llm.vision_base_url] = llm.vision_api_key or llm.api_key
    return keys


# ------------------------------------------------------------------- (a) identity
def _sha(value: Any) -> str | None:
    return hashlib.sha256(str(value).encode("utf-8")).hexdigest()[:12] if value else None


async def identity(
    roles: dict[str, dict[str, Any]], keys: dict[str, str | None], transport: httpx.AsyncBaseTransport | None,
) -> tuple[dict[str, dict[str, Any]], dict[str, list[list[float]]]]:
    """What each endpoint says about each configured model, and the embedding models' probe vectors."""
    served: dict[str, dict[str, Any]] = {}
    vectors: dict[str, list[list[float]]] = {}
    by_url: dict[str, dict[str, str]] = {}
    for role in roles.values():
        by_url.setdefault(role["base_url"], {})[role["model"]] = role["kind"]
    async with httpx.AsyncClient(transport=transport, timeout=120) as http:
        for base_url, names in by_url.items():
            headers = {"Authorization": f"Bearer {keys.get(base_url) or ''}"}
            base = base_url.rstrip("/")
            listed = await _get_json(http, f"{base}/models", headers)
            info = await _get_json(http, f"{base}/model/info", headers)
            models = {m.get("id"): m for m in (listed or {}).get("data", []) if isinstance(m, dict)}
            infos = {i.get("model_name"): i for i in (info or {}).get("data", []) if isinstance(i, dict)}
            for name, kind in names.items():
                entry = models.get(name) or {}
                record: dict[str, Any] = {
                    "model_info_readable": info is not None,
                    "listed": name in models if listed is not None else None,
                    "mode": entry.get("mode"), "max_input_tokens": entry.get("max_input_tokens"),
                    "max_output_tokens": entry.get("max_output_tokens"),
                }
                if name in infos:
                    model_info, params = infos[name].get("model_info") or {}, infos[name].get("litellm_params") or {}
                    record.update(
                        deployment_id=model_info.get("id"), upstream_model=params.get("model"),
                        model_source=model_info.get("model_source"), quantization=model_info.get("quantization"),
                        extra_body=params.get("extra_body"), upstream_host=_sha(params.get("api_base")),
                    )
                probe, vecs = await _probe(http, base, headers, name, kind)
                record.update(probe)
                served[name] = record
                if vecs:
                    vectors[name] = vecs
    return served, vectors


async def _get_json(http: httpx.AsyncClient, url: str, headers: dict[str, str]) -> dict[str, Any] | None:
    try:
        response = await http.get(url, headers=headers)
    except httpx.HTTPError:
        return None
    if response.status_code != 200:
        return None
    with contextlib.suppress(ValueError):
        data = response.json()
        return data if isinstance(data, dict) else None
    return None


async def _probe(
    http: httpx.AsyncClient, base: str, headers: dict[str, str], name: str, kind: str,
) -> tuple[dict[str, Any], list[list[float]]]:
    """One minimal request: the response's own model, fingerprint, prompt tokens (and vectors)."""
    try:
        if kind == "embedding":
            response = await http.post(f"{base}/embeddings", headers=headers, json={"model": name, "input": list(PROBE_SENTENCES)})
        else:
            response = await http.post(f"{base}/chat/completions", headers=headers, json={
                "model": name, "messages": [{"role": "user", "content": PROBE_PROMPT}], "max_tokens": 16, "temperature": 0,
            })
    except httpx.HTTPError as exc:
        return {"probe_error": f"{type(exc).__name__}"}, []
    if response.status_code != 200:
        return {"probe_error": f"HTTP {response.status_code}"}, []
    try:
        data = response.json()
    except ValueError:
        return {"probe_error": "not JSON"}, []
    if not isinstance(data, dict):
        return {"probe_error": "not a JSON object"}, []
    usage = data.get("usage") or {}
    out: dict[str, Any] = {
        "response_model": data.get("model"), "system_fingerprint": data.get("system_fingerprint"),
        "probe_prompt_tokens": usage.get("prompt_tokens"),
    }
    vectors: list[list[float]] = []
    if kind == "embedding":
        vectors = [list(map(float, item.get("embedding") or [])) for item in data.get("data") or []]
        out["dimensions"] = len(vectors[0]) if vectors else None
    return out, vectors


def cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    norm = math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b))
    return dot / norm if norm else 0.0


def min_cosine(now: list[list[float]], before: list[list[float]]) -> float | None:
    if not now or not before or len(now) != len(before) or any(len(a) != len(b) for a, b in zip(now, before)):
        return None
    return min(cosine(a, b) for a, b in zip(now, before))


# ------------------------------------------------------------------- (b) the suite
def citation_check(env: dict[str, str], transport: Any, model: str) -> dict[str, Any]:
    """The citation check on the regression set, as the gateway serves it now and as a run judges:
    the check's own settings (`CitationCheckSettings`: stage 1's effort, the two-stage switch, stage 2)."""
    bcs = _load("bench_citation_support")
    items = bcs.read_jsonl(CITATION_SET / "set.jsonl")
    check = citation_check_settings_from_env(env)
    second = {"model": check.second_model, "effort": check.second_effort, "max_tokens": check.second_max_tokens} if check.two_stage else None
    with _environ(env), _transport_patch(bcs, transport):
        rows, cost = asyncio.run(bcs.score(items, "judge", model=model, effort=check.effort, fake=False, concurrency=1, second=second))
    return {"verdicts": {r["id"]: r.get("score") for r in rows}, "requests": cost.get("requests"),
            "tokens": cost.get("total_tokens"), "seconds": cost.get("seconds")}


@contextlib.contextmanager
def _environ(env: dict[str, str]) -> Iterator[None]:
    """`os.environ` as `env` for code that reads it directly (the bench scripts)."""
    saved = dict(os.environ)
    os.environ.clear()
    os.environ.update(env)
    try:
        yield
    finally:
        os.environ.clear()
        os.environ.update(saved)


@contextlib.contextmanager
def _transport_patch(module: Any, transport: Any) -> Iterator[None]:
    """Make a bench script's own `_fake_llm(False)` hand out `transport` (None: the real endpoint)."""
    original = module._fake_llm

    @contextlib.contextmanager
    def patched(_enabled: bool) -> Iterator[Any]:
        yield transport

    module._fake_llm = patched
    try:
        yield
    finally:
        module._fake_llm = original


def book_run(env: dict[str, str], transport: Any, work: Path) -> dict[str, Any]:
    """The tiny fixed book, written and reviewed by the engine; deterministic checks and the finals."""
    from engine.cli import main as engine_main  # noqa: PLC0415

    out = work / "book"
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    shutil.copyfile(DATA / "book_structure.json", out / "book_structure.json")
    argv = [
        "--mode", "book", "-i", str(DATA / "book_input.txt"), "-o", str(out), "-j", "book_structure.json", "--use-json",
        "--kb-dir", str(BOOK_KB), "--no-pdf", "--no-tex", "--no-figures", "--no-bib-lookup", "--concurrency", "1",
        "--language", "cs",
    ]
    started = time.perf_counter()
    with contextlib.redirect_stdout(open(os.devnull, "w")):  # noqa: SIM115 - the engine's console log
        exit_code = engine_main(argv, env=env, transport=transport)
    seconds = round(time.perf_counter() - started, 1)
    quality = _load("bench_engines").quality_metrics(out)
    usage = [json.loads(line) for line in (out / "llm_usage.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()] \
        if (out / "llm_usage.jsonl").is_file() else []
    repairs = sum(1 for u in usage if str(u.get("label", "")).endswith(".repair"))
    schema_failures = sum(1 for u in usage if "SchemaError" in str(u.get("error") or ""))
    leaves = _load("bench_review").load_run(out)
    open_serious = 0
    for leaf in leaves.values():
        last = leaf.reviews.get(_last_label(leaf)) or {}
        open_serious += sum(1 for issue in last.get("issues") or [] if str(issue.get("severity", "")).lower() in {"major", "critical"})
    finals = {
        key: {"title": leaf.title, "summary": leaf.summary, "target_words": leaf.target_words, "language": leaf.language,
              "text": leaf.texts.get("final", ""), "context": leaf.contexts.get("final", "")}
        for key, leaf in leaves.items()
    }
    return {
        "exit_code": exit_code, "seconds": seconds, "leaves": quality.get("leaves"),
        "sections_present": quality.get("sections_present"),
        "wrong_language_sections": quality.get("wrong_language_sections"),
        "citations": quality.get("citations"), "citation_resolution_rate": quality.get("citation_resolution_rate"),
        "page_budget_in_range": quality.get("page_budget_in_range"),
        "repairs": repairs, "schema_failures": schema_failures, "open_serious_issues": open_serious,
        "requests": len(usage), "tokens": sum(int(u.get("total_tokens") or 0) for u in usage), "finals": finals,
    }


def _last_label(leaf: Any) -> str:
    rounds = sorted((label for label in leaf.reviews if label.startswith("round")), key=lambda s: int(s[5:] or 0))
    return rounds[-1] if rounds else "draft"


def judge_pairs(
    env: dict[str, str], transport: Any, model: str, now: dict[str, dict[str, Any]], before: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """Blind judgements of `now`'s sections against `before`'s: per leaf `now`, `before` or `tie`."""
    review = _load("bench_review")

    def leaf(key: str, data: dict[str, Any]) -> Any:
        return review.Leaf(
            key=key, title=data["title"], summary=data["summary"], target_words=data["target_words"],
            language=data["language"], texts={"final": data["text"]}, reviews={}, contexts={"final": data["context"]},
        )

    async def run() -> dict[str, Any]:
        ledger = UsageLedger(None)
        llm = LLMClient(llm_settings_from_env(env), ledger=ledger, sink=MemorySink(), concurrency=1, transport=transport)
        verdicts: dict[str, str] = {}
        failures: list[str] = []
        try:
            for key in sorted(k for k in now if k in before):
                flip = random.Random(f"{JUDGE_SEED}:{key}").random() < 0.5
                try:
                    judged = await review.judge_leaf(llm, model, None, leaf(key, now[key]), leaf(key, before[key]), "final", "final", flip)
                except Exception as exc:  # noqa: BLE001 - one failed judgement is reported, not fatal
                    verdicts[key] = "failed"
                    failures.append(f"{key}: {type(exc).__name__}")
                    continue
                verdicts[key] = {"A": "now", "B": "before", "tie": "tie"}[judged.verdict["overall"]]
        finally:
            await llm.aclose()
        return {"verdicts": verdicts, "failures": failures, "tokens": ledger.totals()["total_tokens"]}

    return asyncio.run(run())


def retrieval(transport: Any, work: Path) -> tuple[dict[str, float], dict[str, int]]:
    """Dense recall@k per bench question set (`bench_retrieval.py`, the configured embedding model),
    and each set's size."""
    bench = _load("bench_retrieval")
    recall: dict[str, float] = {}
    sizes: dict[str, int] = {}
    for kb in RETRIEVAL_BENCHES:
        retriever = bench.EngineRetriever("dense", "dense", None, transport)
        work_dir = work / f"retrieval-{kb.name}"
        work_dir.mkdir(parents=True, exist_ok=True)
        try:
            for result in bench.evaluate(retriever, kb, RETRIEVAL_K, work_dir):
                recall[f"{kb.name}/{result.set_name}"] = round(result.recall, 4)
                sizes[f"{kb.name}/{result.set_name}"] = result.n
        finally:
            with contextlib.suppress(Exception):
                retriever.close()
    return recall, sizes


def vision(env: dict[str, str], transport: Any) -> dict[str, Any] | None:
    """The vision model describes the fixed chart, as figure description does in a run."""
    from engine.figures.describe import FigureDescriber  # noqa: PLC0415
    from engine.figures.types import FigureRecord  # noqa: PLC0415

    settings = llm_settings_from_env(env)
    if not settings.vision_model:
        return None
    image = DATA / "chart.png"
    record = FigureRecord(
        id="chart", source_id="model-check", rel_path="model-check/chart.png", locator="image", number=None, index=1,
        asset=image.name, width=900, height=600, sha256=hashlib.sha256(image.read_bytes()).hexdigest(), phash="0" * 16,
        origin="image",
    )

    async def run() -> dict[str, Any]:
        llm = LLMClient(settings, ledger=UsageLedger(None), sink=MemorySink(), concurrency=1, transport=transport)
        try:
            described = await FigureDescriber(llm)._ask(record, DATA)
        except Exception as exc:  # noqa: BLE001 - reported as a failed check, after the rest is measured
            return {"error": type(exc).__name__, "description": "", "kind": ""}
        finally:
            await llm.aclose()
        return {"kind": str(described.kind), "description": described.description}

    out = asyncio.run(run())
    out["facts"] = sorted(chart_facts(out["description"]))
    return out


def _fold(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", text.lower()) if not unicodedata.combining(c))


def chart_facts(description: str) -> set[str]:
    folded = _fold(description)
    return {name for name, pattern in CHART_FACTS.items() if re.search(pattern, folded)}


def run_suite(env: dict[str, str], transport_factory: Any, work: Path, roles: dict[str, dict[str, Any]],
              skip: set[str]) -> dict[str, Any]:
    keys = _endpoints(env)
    served, vectors = asyncio.run(identity(roles, keys, transport_factory()))
    result: dict[str, Any] = {"identity": served, "vectors": vectors}
    if _stopped(transport_factory):
        return result
    if "citation" not in skip:
        # The engine's citation check judges by its own settings (issue #461; by default the single
        # stage at the global effort, as before), not the reviewer's effort: so does this.
        result["citation"] = citation_check(env, transport_factory(), roles["reviewer"]["model"])
    if _stopped(transport_factory):
        return result
    if "book" not in skip:
        result["book"] = book_run(env, transport_factory(), work)
    if _stopped(transport_factory):
        return result
    if "retrieval" not in skip:
        with _environ(env):
            result["retrieval"], result["retrieval_n"] = retrieval(transport_factory(), work)
    if _stopped(transport_factory):
        return result
    if "vision" not in skip and "vision" in roles:
        result["vision"] = vision(env, transport_factory())
    return result


# ------------------------------------------------------------------- (c) verdicts
@dataclasses.dataclass
class Finding:
    measure: str
    before: Any
    now: Any
    noise: Any
    state: str  # same | within noise | better | worse | failed | changed | beyond noise, not worse
    leaning: str = ""  # within noise: which way it moved ("worse", "better"), when that has a direction

    def line(self) -> str:
        noise = f", run-to-run noise {self.noise}" if self.noise is not None else ""
        return f"{self.measure}: {self.before} -> {self.now}{noise} ({self.state})"


def _num(before: float | None, now: float | None, noise: float, *, higher_is_better: bool, measure: str) -> Finding:
    if before is None or now is None:
        return Finding(measure, before, now, noise, "same" if before == now else "changed")
    delta = now - before
    direction = "" if abs(delta) < 1e-9 else ("better" if (delta > 0) == higher_is_better else "worse")
    if abs(delta) < 1e-9:
        state = "same"
    elif abs(delta) <= noise + 1e-9:
        state = "within noise"
    else:
        state = direction
    return Finding(measure, before, now, noise, state, direction if state == "within noise" else "")


def identity_changes(before: dict[str, Any], now: dict[str, Any], unstable: set[str]) -> list[Finding]:
    """What the gateway reports differently now. A probe that failed is a failed check (and its
    fields are not compared); `/model/info` no longer readable is one finding, not six."""
    out: list[Finding] = []
    skip = set(unstable)
    if now.get("probe_error"):
        out.append(Finding("gateway: the probe request failed", None, now["probe_error"], None, "failed"))
        skip |= PROBE_FIELDS
    if before.get("model_info_readable") and not now.get("model_info_readable"):
        out.append(Finding("gateway: /model/info is not readable now", "readable", "not readable", None, "changed"))
        skip |= INFO_FIELDS
    for field in IDENTITY_FIELDS:
        if field in skip or (field not in before and field not in now):
            continue
        if before.get(field) != now.get(field):
            kind = "model changed" if field in MODEL_FIELDS else "serving changed"
            out.append(Finding(f"gateway ({kind}): {field}", before.get(field), now.get(field), None, "changed"))
    return out


def verdict(findings: list[Finding]) -> str:
    """`unchanged` is the gateway reporting the same thing and every measure within its noise - not
    identical output, which a model never gives twice."""
    if any(f.state in {"worse", "failed"} for f in findings):
        return "regressed"
    if any(f.state not in {"same", "within noise"} for f in findings):
        return "changed, within noise"
    # Several measures drifting the worse way, none beyond its band: no longer "unchanged".
    if sum(1 for f in findings if f.state == "within noise" and f.leaning == "worse") >= 2:
        return "changed, within noise"
    return "unchanged"


def band(noise: dict[str, Any], key: str, unit: float) -> float:
    """The run-to-run band of a measure: what two recording runs differed by, but never less than
    one unit of it (one leaf, one flag, one fact, one question): two runs that happened to agree
    do not make every later one-unit move a regression."""
    return max(float(noise.get(key) or 0.0), unit)


def flips(now: dict[str, float | None], before: dict[str, float | None]) -> int:
    bcs = _load("bench_citation_support")
    return len(bcs.flags(now) ^ bcs.flags(before))


def compare(baseline: dict[str, Any], now: dict[str, Any], env: dict[str, str], transport_factory: Any) -> dict[str, Any]:
    """Per role: its findings and verdict. Calls the judge (writer and judge evidence)."""
    roles = now["roles"]
    noise = baseline.get("noise") or {}
    unstable = set(baseline.get("unstable_fields") or [])
    out: dict[str, Any] = {}

    def served(role: str) -> list[Finding]:
        name = roles[role]["model"]
        before_role = (baseline.get("roles") or {}).get(role, {})
        if before_role.get("model") not in (None, name):
            return [Finding("configured model", before_role.get("model"), name, None, "changed")]
        return identity_changes((baseline.get("identity") or {}).get(name, {}), now["identity"].get(name, {}), unstable)

    # reviewer: the citation check
    findings = served("reviewer")
    if "citation" in now and "citation" in baseline:
        bcs = _load("bench_citation_support")
        items = bcs.read_jsonl(CITATION_SET / "set.jsonl")
        labels = bcs.read_labels(CITATION_SET / "labels.jsonl")
        flipped = flips(now["citation"]["verdicts"], baseline["citation"]["verdicts"])
        # Flips over 180 pairs measured once between two runs: widened to about the 95 % upper bound of
        # a count seen once (m + 2 sqrt m). The first real check flipped 3 where the recording runs
        # differed by 1.
        measured = float(noise.get("citation_flips") or 0)
        allowed = int(max(1.0, measured + 2 * math.sqrt(measured)))
        state = "same" if flipped == 0 else ("within noise" if flipped <= allowed else "beyond noise, not worse")
        findings.append(Finding("citation check: flags flipped against the baseline", 0, flipped, allowed, state))
        for line in bcs.regressions(items, labels, now["citation"]["verdicts"], baseline["citation"]["verdicts"]):
            findings.append(Finding(f"citation check: {line}", None, None, None, "worse"))
    if "book" in now and "book" in baseline:
        findings.append(_num(baseline["book"]["open_serious_issues"], now["book"]["open_serious_issues"],
                             band(noise, "open_serious_issues", 1), higher_is_better=False,
                             measure="tiny book: serious issues the last review left open"))
    out["reviewer"] = findings

    # writer: the tiny book
    findings = served("writer")
    if "book" in now:
        book, before_book = now["book"], baseline.get("book") or {}
        failed = []
        if book["exit_code"] != 0:
            failed.append(f"the engine exited {book['exit_code']}")
        if book["sections_present"] != book["leaves"]:
            failed.append(f"{book['sections_present']} of {book['leaves']} sections written")
        if book["schema_failures"]:
            failed.append(f"{book['schema_failures']} schema failure(s)")
        if book["wrong_language_sections"]:
            failed.append(f"{book['wrong_language_sections']} section(s) not in Czech")
        if book["citation_resolution_rate"] not in (None, 1.0):
            failed.append(f"citation resolution {book['citation_resolution_rate']}")
        for line in failed:
            findings.append(Finding(f"tiny book: {line}", None, None, None, "failed"))
        if before_book:
            findings.append(_num(before_book.get("page_budget_in_range"), book["page_budget_in_range"],
                                 band(noise, "page_budget_in_range", 1 / max(1, book["leaves"] or 1)), higher_is_better=True,
                                 measure="tiny book: sections within the page budget (share)"))
            findings.append(_num(before_book.get("repairs"), book["repairs"], band(noise, "repairs", 1),
                                 higher_is_better=False, measure="tiny book: structured-output repairs"))
            judged = judge_pairs(env, transport_factory(), roles["judge"]["model"], book["finals"], before_book["finals"])
            for failure in judged["failures"]:
                findings.append(Finding(f"blind judge failed on {failure}", None, None, None, "failed"))
            now_net = sum(v == "before" for v in judged["verdicts"].values()) - sum(v == "now" for v in judged["verdicts"].values())
            allowed = int(band(noise, "judge_net", 1))
            state = "same" if now_net <= 0 and all(v == "tie" for v in judged["verdicts"].values()) else (
                "worse" if now_net > allowed else ("better" if now_net < -allowed else "within noise"))
            findings.append(Finding(
                f"blind judge, new sections vs recorded ({judged['verdicts']}): recorded better minus new better",
                0, now_net, allowed, state, "worse" if state == "within noise" and now_net > 0 else ""))
            now["book"]["judge"] = judged
    out["writer"] = findings

    # judge: its consistency with its recorded verdicts on the recorded pair
    findings = served("judge")
    reference = (baseline.get("judge") or {})
    if reference.get("verdicts") and (baseline.get("book") or {}).get("finals") and reference.get("finals_b"):
        again = judge_pairs(env, transport_factory(), roles["judge"]["model"], reference["finals_b"], baseline["book"]["finals"])
        agree = sum(again["verdicts"].get(k) == v for k, v in reference["verdicts"].items())
        total = len(reference["verdicts"])
        allowed = max(total - int(noise.get("judge_agreement", total)), 1)
        for failure in again["failures"]:
            findings.append(Finding(f"judge failed on {failure}", None, None, None, "failed"))
        findings.append(Finding(f"judge agrees with its recorded verdicts (of {total})", total, agree, allowed,
                                "same" if agree == total else ("within noise" if total - agree <= allowed else "changed"),
                                "worse" if 0 < total - agree <= allowed else ""))
        now["judge_consistency"] = again
    out["judge"] = findings

    # embeddings
    findings = served("embeddings")
    name = roles["embeddings"]["model"]
    vec_min = min_cosine(now["vectors"].get(name, []), (baseline.get("vectors") or {}).get(name, []))
    if vec_min is not None:
        floor = float(noise.get("vector_min_cosine", 1.0)) - 1e-4
        state = "same" if vec_min >= 0.999999 else ("within noise" if vec_min >= floor else "beyond noise, not worse")
        findings.append(Finding("probe vectors: lowest cosine to the recorded ones", 1.0, round(vec_min, 6), floor, state))
    for key, value in sorted((now.get("retrieval") or {}).items()):
        before_value = (baseline.get("retrieval") or {}).get(key)
        unit = 1 / max(1, int((now.get("retrieval_n") or {}).get(key) or 1))
        findings.append(_num(before_value, value, max(float((noise.get("retrieval") or {}).get(key, 0.0)), unit),
                             higher_is_better=True, measure=f"dense recall@{RETRIEVAL_K} {key}"))
    out["embeddings"] = findings

    # vision
    if "vision" in roles:
        findings = served("vision")
        if now.get("vision") is not None and now["vision"].get("error"):
            findings.append(Finding("vision: the description failed", None, now["vision"]["error"], None, "failed"))
        elif now.get("vision") is not None and baseline.get("vision"):
            before_facts, now_facts = len(baseline["vision"]["facts"]), len(now["vision"]["facts"])
            findings.append(_num(before_facts, now_facts, band(noise, "vision_facts", 1), higher_is_better=True,
                                 measure=f"chart facts named (of {len(CHART_FACTS)})"))
        out["vision"] = findings
    if "citation_check_second" in roles:  # the two-stage check's stage 2: what the gateway serves under its name
        out["citation_check_second"] = served("citation_check_second")
    return {
        role: {
            "model": roles[role]["model"], "verdict": verdict(out[role]), "summary": summary(out[role]),
            "served": served_as(now["identity"].get(roles[role]["model"], {})),
            "findings": [dataclasses.asdict(x) | {"line": x.line()} for x in out[role]],
        }
        for role in ROLES if role in out
    }


def summary(findings: list[Finding]) -> str:
    """What stands behind a verdict, in a few words: the model or the serving changed, a measure
    moved beyond its noise without getting worse."""
    parts = []
    model = [f.measure.split(": ", 1)[1] for f in findings if f.measure.startswith("gateway (model changed)")]
    serving = [f.measure.split(": ", 1)[1] for f in findings if f.measure.startswith("gateway (serving changed)")]
    if model:
        parts.append(f"the model changed ({', '.join(model)})")
    if serving:
        parts.append(f"serving changed ({', '.join(serving)})")
    unreadable = [f.measure.split(": ", 1)[1] for f in findings if f.measure == "gateway: /model/info is not readable now"]
    if unreadable:
        parts.append("the gateway's /model/info is not readable now")
    beyond = [f.measure for f in findings if f.state == "beyond noise, not worse"]
    if beyond:
        parts.append("beyond noise but not worse: " + "; ".join(beyond))
    return "; ".join(parts)


def served_as(record: dict[str, Any]) -> str:
    """What the gateway says it serves under a name, in one line (the report's evidence)."""
    parts = [f"{field}={record[field]}" for field in (
        "upstream_model", "model_source", "quantization", "deployment_id", "response_model", "probe_prompt_tokens", "dimensions",
    ) if record.get(field) is not None]
    if record.get("probe_error"):
        parts.append(f"probe failed: {record['probe_error']}")
    if record.get("listed") is False:
        parts.append("not listed by /models")
    return ", ".join(parts) or "nothing reported"


# ------------------------------------------------------------------- record
def measure_noise(first: dict[str, Any], second: dict[str, Any], judge_runs: list[dict[str, Any]]) -> tuple[dict[str, Any], list[str]]:
    """How far two runs of the suite on the same models differed: the bands a check compares within."""
    noise: dict[str, Any] = {}
    if "citation" in first and "citation" in second:
        noise["citation_flips"] = flips(second["citation"]["verdicts"], first["citation"]["verdicts"])
    if "book" in first and "book" in second:
        for measure in ("page_budget_in_range", "repairs", "open_serious_issues"):
            a, b = first["book"].get(measure), second["book"].get(measure)
            noise[measure] = round(abs((a or 0) - (b or 0)), 4)
    if judge_runs:
        verdicts = judge_runs[0]["verdicts"]
        noise["judge_net"] = max(
            abs(sum(v == "before" for v in run["verdicts"].values()) - sum(v == "now" for v in run["verdicts"].values()))
            for run in judge_runs
        )
        if len(judge_runs) > 1:
            noise["judge_agreement"] = sum(judge_runs[1]["verdicts"].get(k) == v for k, v in verdicts.items())
    if "retrieval" in first and "retrieval" in second:
        noise["retrieval"] = {k: round(abs(first["retrieval"][k] - second["retrieval"].get(k, 0.0)), 4) for k in first["retrieval"]}
    floors = [min_cosine(second["vectors"].get(n, []), v) for n, v in first["vectors"].items()]
    noise["vector_min_cosine"] = round(min((f for f in floors if f is not None), default=1.0), 6)
    if first.get("vision") and second.get("vision"):
        noise["vision_facts"] = abs(len(first["vision"]["facts"]) - len(second["vision"]["facts"]))
    unstable = sorted({
        field for name, record in first["identity"].items() for field in IDENTITY_FIELDS
        if record.get(field) is not None and second["identity"].get(name, {}).get(field) is not None
        and record.get(field) != second["identity"].get(name, {}).get(field)
    })
    return noise, unstable


class RecordRefused(RuntimeError):
    """A baseline would be recorded from an incomplete measurement: none is written."""


def gateway_gaps(*runs: dict[str, Any]) -> list[str]:
    """Probes that failed, or `/model/info` readable in one recording run and not the other: a
    baseline from such runs would mark the fields unstable, or record nothing to compare with."""
    gaps = []
    for name in runs[0]["identity"]:
        records = [run["identity"].get(name, {}) for run in runs]
        gaps += [f"{name}: probe {r['probe_error']}" for r in records if r.get("probe_error")]
        if len({bool(r.get("model_info_readable")) for r in records}) > 1:
            gaps.append(f"{name}: /model/info readable in only one run")
    return gaps


def measure_gaps(first: dict[str, Any], second: dict[str, Any], judge_runs: list[dict[str, Any]]) -> list[str]:
    """Measurements that failed in a recording run: a baseline holding them would make every later
    check read as better (or keep a failure as the reference)."""
    gaps = []
    for label, run in (("first run", first), ("second run", second)):
        unscored = sum(1 for score in ((run.get("citation") or {}).get("verdicts") or {}).values() if score is None)
        if unscored:
            gaps.append(f"{label}: {unscored} citation pair(s) without a verdict")
        book = run.get("book")
        if book and (book["exit_code"] != 0 or book["sections_present"] != book["leaves"] or book["schema_failures"]
                     or book.get("wrong_language_sections") or book.get("citation_resolution_rate") not in (None, 1.0)):
            gaps.append(f"{label}: the tiny book failed (exit {book['exit_code']}, {book['sections_present']} of {book['leaves']} sections)")
        if (run.get("vision") or {}).get("error"):
            gaps.append(f"{label}: vision {run['vision']['error']}")
    for i, judged in enumerate(judge_runs, 1):
        if judged.get("failures"):
            gaps.append(f"judgement {i}: {', '.join(judged['failures'])}")
    return gaps


def record(env: dict[str, str], transport_factory: Any, work: Path, skip: set[str]) -> dict[str, Any]:
    roles = role_models(env)
    first = run_suite(env, transport_factory, work / "first", roles, skip)
    if _stopped(transport_factory):
        return {}
    second = run_suite(env, transport_factory, work / "second", roles, skip)
    if _stopped(transport_factory):
        return {}
    judge_runs: list[dict[str, Any]] = []
    if "book" in first and "book" in second:
        for _ in range(2):  # the judge on the same pair twice: its own consistency
            judge_runs.append(judge_pairs(env, transport_factory(), roles["judge"]["model"], second["book"]["finals"], first["book"]["finals"]))
    if _stopped(transport_factory):
        return {}
    incomplete = gateway_gaps(first, second) + measure_gaps(first, second, judge_runs)
    if incomplete:
        raise RecordRefused("a recording run measured something incompletely: " + "; ".join(incomplete))
    noise, unstable = measure_noise(first, second, judge_runs)
    baseline = {
        "recorded_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "roles": roles,
        "identity": first["identity"], "vectors": first["vectors"], "unstable_fields": unstable, "noise": noise,
        **{k: first[k] for k in ("citation", "book", "retrieval", "vision") if k in first},
    }
    if judge_runs:
        baseline["judge"] = {"verdicts": judge_runs[0]["verdicts"], "finals_b": second["book"]["finals"]}
    return baseline


# ------------------------------------------------------------------- report
def render(report: dict[str, Any]) -> str:
    lines = [f"# Model check {report['at']}", "",
             f"Baseline recorded {report.get('baseline_recorded_at') or '(none)'}; overall: **{report['overall']}**.", "",
             "| role | model | verdict |", "|---|---|---|"]
    for role, data in report["roles"].items():
        qualifier = f" - {data['summary']}" if data.get("summary") else ""
        lines.append(f"| {role} | `{data['model']}` | {data['verdict']}{qualifier} |")
    for role, data in report["roles"].items():
        lines += ["", f"## {role}: {data['verdict']}", "", f"Served as: {data['served']}", ""]
        lines += [f"- {f['line']}" for f in data["findings"]] or ["- every measure as recorded"]
    cost = report.get("cost") or {}
    lines += ["", "## Cost", "", f"- {cost.get('tokens', 0)} tokens in about {cost.get('seconds', 0)} s"]
    return "\n".join(lines) + "\n"


# ------------------------------------------------------------------- main
class GatewayStopped(httpx.TransportError):
    """The gateway answered 429 once: nothing more is sent (it is shared, and never pushed)."""


class StopAt429:
    """Transports to the real endpoints that stop the whole check at the first 429: that response
    is handed back as it is, and every later request fails at once without leaving the machine."""

    def __init__(self, inner: Any = httpx.AsyncHTTPTransport) -> None:
        self.tripped: str | None = None
        self._inner_factory = inner

    def __call__(self) -> httpx.AsyncBaseTransport:
        guard = self

        class Transport(httpx.AsyncBaseTransport):
            def __init__(self) -> None:
                self._inner = guard._inner_factory()

            async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
                if guard.tripped:
                    raise GatewayStopped(f"stopped after a 429 from {guard.tripped}")
                response = await self._inner.handle_async_request(request)
                if response.status_code == 429:
                    guard.tripped = request.url.host
                return response

            async def aclose(self) -> None:
                await self._inner.aclose()

        return Transport()


@contextlib.contextmanager
def _fake(enabled: bool) -> Iterator[Any]:
    """A factory of transports to the deterministic fake, or to the real endpoints behind `StopAt429`."""
    if not enabled:
        yield StopAt429()
        return
    sys.path.insert(0, str(REPO_ROOT / "tests" / "engine"))
    from fake_llm import FakeLLM  # noqa: PLC0415

    fake = FakeLLM()
    yield fake.transport


def fake_env(env: dict[str, str]) -> dict[str, str]:
    out = {k: v for k, v in env.items() if not k.startswith(("AUTOGENBOOK_", "OPENROUTER_"))}
    out.update(
        AUTOGENBOOK_LLM_BASE_URL="http://fake.local/v1", AUTOGENBOOK_LLM_API_KEY="fake",
        AUTOGENBOOK_LLM_MODEL="fake-writer", AUTOGENBOOK_LLM_MINI_MODEL="fake-mini", AUTOGENBOOK_JUDGE_MODEL="fake-judge",
        AUTOGENBOOK_EMBED_MODEL="fake-embed", AUTOGENBOOK_VISION_MODEL="fake-vision", AUTOGENBOOK_RERANK="none",
        AUTOGENBOOK_PRICING_DISABLED="1",
    )
    return out


def real_env(env: dict[str, str]) -> dict[str, str]:
    """One request in flight everywhere, and no waiting out a throttled gateway (`StopAt429`
    stops the check instead): the gateway is shared with every run of the deployment."""
    return {**env, "AUTOGENBOOK_CONCURRENCY": "1", "AUTOGENBOOK_EMBED_CONCURRENCY": "1", "AUTOGENBOOK_LLM_RETRY_BUDGET_S": "0"}


def _stopped(transport_factory: Any) -> str | None:
    return getattr(transport_factory, "tripped", None)


def _usage(result: dict[str, Any]) -> int:
    total = int((result.get("citation") or {}).get("tokens") or 0) + int((result.get("book") or {}).get("tokens") or 0)
    total += int(((result.get("book") or {}).get("judge") or {}).get("tokens") or 0)
    total += int((result.get("judge_consistency") or {}).get("tokens") or 0)
    return total


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", nargs="?", choices=("check", "record"), default="check")
    parser.add_argument("--baseline", type=Path, default=DEFAULT_BASELINE)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help="where the dated report goes")
    parser.add_argument("--skip", default="", help="comma-separated: citation, book, retrieval, vision")
    parser.add_argument("--fake-llm", action="store_true", help="the deterministic fake instead of the gateway")
    args = parser.parse_args(argv)
    env = fake_env(dict(os.environ)) if args.fake_llm else real_env(dict(os.environ))
    skip = {s.strip() for s in args.skip.split(",") if s.strip()}
    started = time.perf_counter()
    with _fake(args.fake_llm) as transport_factory:
        try:
            return _run(args, env, skip, started, transport_factory)
        except RecordRefused as exc:
            print(f"not recorded: {exc}", file=sys.stderr)
            return 4
        except Exception:
            if _stopped(transport_factory):  # whatever the 429 broke on the way: no verdict
                print(f"stopped: the gateway answered 429 ({_stopped(transport_factory)}); no verdict, nothing recorded", file=sys.stderr)
                return 3
            raise


def _run(args: argparse.Namespace, env: dict[str, str], skip: set[str], started: float, transport_factory: Any) -> int:
    with tempfile.TemporaryDirectory(prefix="model-check-") as tmp:
        work = Path(tmp)
        if args.command == "record":
            baseline = record(env, transport_factory, work, skip)
            if _stopped(transport_factory):
                print(f"stopped: the gateway answered 429 ({_stopped(transport_factory)}); no baseline written", file=sys.stderr)
                return 3
            args.baseline.parent.mkdir(parents=True, exist_ok=True)
            args.baseline.write_text(json.dumps(baseline, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
            print(f"baseline recorded: {args.baseline} (noise: {json.dumps(baseline['noise'], ensure_ascii=False)})")
            return 0
        if not args.baseline.is_file():
            print(f"no baseline at {args.baseline}: run `record` first", file=sys.stderr)
            return 2
        baseline = json.loads(args.baseline.read_text(encoding="utf-8"))
        roles = role_models(env)
        now = run_suite(env, transport_factory, work, roles, skip)
        now["roles"] = roles
        if not _stopped(transport_factory):
            verdicts = compare(baseline, now, env, transport_factory)
        if _stopped(transport_factory):
            print(f"stopped: the gateway answered 429 ({_stopped(transport_factory)}); no verdict", file=sys.stderr)
            return 3
    at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H%MZ")
    overall = "regressed" if any(v["verdict"] == "regressed" for v in verdicts.values()) else (
        "changed, within noise" if any(v["verdict"] != "unchanged" for v in verdicts.values()) else "unchanged")
    report = {
        "at": at, "overall": overall, "baseline_recorded_at": baseline.get("recorded_at"), "roles": verdicts,
        "identity": now["identity"], "measures": {k: now[k] for k in ("citation", "book", "retrieval", "vision") if k in now},
        "cost": {"tokens": _usage(now), "seconds": round(time.perf_counter() - started)},
    }
    for block in report["measures"].values():
        if isinstance(block, dict):
            block.pop("finals", None)
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / f"model-check-{at}.json").write_text(json.dumps(report, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    (args.out / f"model-check-{at}.md").write_text(render(report), encoding="utf-8")
    print(render(report))
    print(f"report: {args.out / f'model-check-{at}.md'}")
    return 1 if overall == "regressed" else 0


if __name__ == "__main__":
    raise SystemExit(main())
