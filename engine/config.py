"""Immutable run configuration, resolved once from argv + environment.

Nothing in the engine reads `os.environ` after `RunConfig.from_args` has run:
every setting a component needs is passed to it from here, so two runs in one
process never interfere (the old engine's process-global prompt registry,
usage totals and logger are what forced the API to shell out).
"""

from __future__ import annotations

import argparse
import os
import re
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any, Mapping

from engine.errors import ConfigError

DEFAULT_OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
DEFAULT_MODEL = "openai/gpt-5-mini"
DEFAULT_EMBED_MODEL = "qwen3-embedding-4b"
DEFAULT_RERANK_MODEL = "qwen3-reranker-4b"
REASONING_EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh")
# A role's effort that sends no `reasoning_effort` at all: the model's own default (a `-thinking`
# alias thinks), not the global effort.
MODEL_DEFAULT_EFFORT = "default"
# The citation check's two stages (issue #461, docs/ENGINE_REWRITE.md A.9): stage 1, the run's
# main model, decides `supported` and `unsupported`; only its `partial` pairs go to stage 2. Off by
# default: on the two bench books it did not raise the share of supported final citations.
DEFAULT_CITATION_CHECK_SECOND_MODEL = "deepseek-v4.1-flash-thinking"
DEFAULT_CITATION_CHECK_SECOND_MAX_TOKENS = 8000
DEFAULT_TTS_MODEL = "openai/gpt-4o-mini-tts-2025-12-15"
DEFAULT_CONCURRENCY = 4
MODES = ("book", "paper", "presentation")
DEFAULT_STRUCTURE_FILE = {
    "book": "book_structure.json",
    "paper": "paper_structure.json",
    "presentation": "presentation_structure.json",
}
DEFAULT_INPUT_FILE = {
    "book": "book_input.txt",
    "paper": "paper_input.txt",
    "presentation": "presentation_input.txt",
}

_TRUE = {"1", "true", "yes", "on"}
_FALSE = {"0", "false", "no", "off"}


def _json_safe(value: Any) -> Any:
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    return value


def _env_str(env: Mapping[str, str], name: str, default: str = "") -> str:
    value = env.get(name)
    return value.strip() if value and value.strip() else default


def _env_bool(env: Mapping[str, str], name: str, default: bool) -> bool:
    value = env.get(name)
    if value is None:
        return default
    value = value.strip().lower()
    if value in _TRUE:
        return True
    if value in _FALSE:
        return False
    return default


def _env_float(env: Mapping[str, str], name: str, default: float) -> float:
    try:
        return float(_env_str(env, name, str(default)))
    except ValueError as exc:
        raise ConfigError(f"{name} must be a number") from exc


def _env_int(env: Mapping[str, str], name: str, default: int) -> int:
    try:
        return int(_env_str(env, name, str(default)))
    except ValueError as exc:
        raise ConfigError(f"{name} must be an integer") from exc


def _normalize_base_url(url: str | None) -> str:
    """Lower-case scheme and host, no trailing slash: what `LLMClient.openai_for` treats as one endpoint."""
    from urllib.parse import urlsplit, urlunsplit

    parts = urlsplit((url or "").strip())
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path.rstrip("/"), parts.query, "")).rstrip("/")


def _dedicated(key: str | None, url: str | None, main_key: str | None, main_url: str | None) -> bool:
    return key != main_key or _normalize_base_url(url) != _normalize_base_url(main_url)


def is_openrouter(url: str) -> bool:
    return "openrouter.ai" in (url or "").lower()


@dataclass(frozen=True)
class LLMSettings:
    base_url: str = DEFAULT_OPENROUTER_BASE_URL
    api_key: str | None = None
    model: str = DEFAULT_MODEL
    mini_model: str = DEFAULT_MODEL
    force_mini: bool = False
    timeout_s: float = 300.0
    max_retries: int = 3
    # How long one request keeps retrying while the endpoint throttles or is
    # unavailable (429/502/503), however many attempts that takes.
    retry_budget_s: float = 600.0
    http_referer: str | None = None
    x_title: str | None = None
    pricing_disabled: bool = False
    pricing_timeout_s: float = 30.0
    pricing_cache_path: Path | None = None
    temperature: float = 0.3
    # OpenAI-style `reasoning_effort` sent with every chat request when set
    # (gpt-oss-120b on e-INFRA spends ~1500 hidden reasoning tokens per call
    # at its default effort). None = not sent; the model's default applies.
    reasoning_effort: str | None = None
    # Writes an agent's answer when the main model keeps answering in another language
    # than the document's (engine/agents/base.py language guard). None = no fallback.
    fallback_model: str | None = None
    # Figure descriptions (`engine.figures.describe`): a model that accepts
    # images. None = off: figures keep only their caption text. The endpoint
    # and key default to the chat endpoint's.
    vision_model: str | None = None
    vision_base_url: str | None = None
    vision_api_key: str | None = None
    # Rebuilding a table picture as a table (`engine.figures.tables`): a second
    # vision model on the same endpoint whose transcription must agree cell for
    # cell. None: only tables the source's text layer confirms are rebuilt.
    table_check_model: str | None = None

    @property
    def is_openrouter(self) -> bool:
        return is_openrouter(self.base_url)

    def resolve(self, role: str = "main") -> str:
        """Model id for an agent role (`main`, `mini` or `vision`); the
        force-mini switch wins over the text roles, as in the old client."""
        if role == "vision":
            if not self.vision_model:
                raise ConfigError("no vision model is configured (AUTOGENBOOK_VISION_MODEL)")
            return self.vision_model
        if self.force_mini or role == "mini":
            return self.mini_model
        return self.model


@dataclass(frozen=True)
class RetrievalSettings:
    kb_dir: Path | None = None
    rebuild_kb: bool = False
    extract_cache_dir: Path | None = None
    ocr: bool = False
    # `auto`: the book's language and English (`engine.retrieval.extract.ocr_languages`).
    ocr_lang: str = "auto"
    chunk_tokens: int = 400
    top_k: int = 6
    candidates: int = 30
    max_chars_total: int = 6000
    item_chars: int = 1500
    dense: str = "auto"  # auto | remote | local | none
    embed_model: str = DEFAULT_EMBED_MODEL
    embed_base_url: str = DEFAULT_OPENROUTER_BASE_URL
    embed_api_key: str | None = None
    embed_dedicated: bool = False  # key differs, or the (normalised) base URL does, from the main chat endpoint
    embed_key_dedicated: bool = False  # ... specifically the key
    embed_concurrency: int = 8  # batches in flight when the key is dedicated
    rerank: str = "remote"  # none | remote | llm
    rerank_model: str = DEFAULT_RERANK_MODEL
    rerank_base_url: str = DEFAULT_OPENROUTER_BASE_URL
    rerank_api_key: str | None = None
    rerank_dedicated: bool = False
    rerank_key_dedicated: bool = False
    enable_web: bool = False
    tavily_api_key: str | None = None
    web_k: int = 5


@dataclass(frozen=True)
class EmbeddingEndpoint:
    """Where embeddings go: the model, its endpoint and key. `dedicated`: a key
    of its own (`AUTOGENBOOK_EMBED_API_KEY`), not the chat key of `llm`."""

    model: str
    base_url: str
    api_key: str | None
    dedicated: bool


def embedding_endpoint(env: Mapping[str, str], llm: "LLMSettings") -> EmbeddingEndpoint:
    """The embedding model, endpoint and key for chat settings `llm` (whose key
    may be a user's own): `AUTOGENBOOK_EMBED_*` win, else `llm`'s endpoint and key."""
    dedicated_key = _env_str(env, "AUTOGENBOOK_EMBED_API_KEY")
    base_url = _env_str(env, "AUTOGENBOOK_EMBED_BASE_URL", llm.base_url)
    return EmbeddingEndpoint(
        model=_env_str(env, "AUTOGENBOOK_EMBED_MODEL", DEFAULT_EMBED_MODEL),
        base_url=base_url,
        api_key=dedicated_key or llm.api_key,
        dedicated=bool(dedicated_key) and dedicated_key != llm.api_key,
    )


def llm_settings_from_env(env: Mapping[str, str], *, base_url: str | None = None) -> LLMSettings:
    """`LLMSettings` from the environment (the one place the variables are
    parsed). `base_url`, when non-empty, wins over the environment."""
    resolved_url = (
        (base_url or "").strip()
        or _env_str(env, "AUTOGENBOOK_LLM_BASE_URL")
        or _env_str(env, "OPENROUTER_BASE_URL")
        or DEFAULT_OPENROUTER_BASE_URL
    )
    # Key precedence follows the API (`api/core/settings.py:resolved_llm_api_key`,
    # which mirrors the old client): OPENROUTER_API_KEY, then AUTOGENBOOK_LLM_API_KEY.
    api_key = (
        _env_str(env, "OPENROUTER_API_KEY")
        or _env_str(env, "AUTOGENBOOK_LLM_API_KEY")
        or _env_str(env, "OPENAI_API_KEY")
        or None
    )
    model = _env_str(env, "AUTOGENBOOK_LLM_MODEL", DEFAULT_MODEL)
    mini = _env_str(env, "AUTOGENBOOK_LLM_MINI_MODEL", model)
    reasoning_effort = _env_str(env, "AUTOGENBOOK_LLM_REASONING_EFFORT").lower() or None
    if reasoning_effort is not None and reasoning_effort not in REASONING_EFFORTS:
        raise ConfigError(f"AUTOGENBOOK_LLM_REASONING_EFFORT must be one of {', '.join(REASONING_EFFORTS)}")
    pricing_cache = _env_str(env, "AUTOGENBOOK_PRICING_CACHE")
    if pricing_cache:
        pricing_cache_path: Path | None = Path(pricing_cache).expanduser()
    elif _env_str(env, "HOME"):
        pricing_cache_path = Path(env["HOME"]).expanduser() / ".cache" / "autogenbook" / "openrouter_pricing.json"
    else:
        pricing_cache_path = None
    return LLMSettings(
        base_url=resolved_url,
        api_key=api_key,
        model=model,
        mini_model=mini,
        force_mini=_env_bool(env, "AUTOGENBOOK_FORCE_MINI_MODEL", False),
        timeout_s=_env_float(env, "OPENROUTER_REQUEST_TIMEOUT_S", 300.0),
        max_retries=max(0, _env_int(env, "OPENROUTER_MAX_RETRIES", 3)),
        retry_budget_s=max(0.0, _env_float(env, "AUTOGENBOOK_LLM_RETRY_BUDGET_S", 600.0)),
        http_referer=_env_str(env, "OPENROUTER_HTTP_REFERER") or None,
        x_title=_env_str(env, "OPENROUTER_X_TITLE") or None,
        pricing_disabled=_env_bool(env, "OPENROUTER_PRICING_DISABLE", False),
        pricing_timeout_s=_env_float(env, "OPENROUTER_PRICING_TIMEOUT", 30.0),
        pricing_cache_path=pricing_cache_path,
        reasoning_effort=reasoning_effort,
        fallback_model=_env_str(env, "AUTOGENBOOK_LLM_FALLBACK_MODEL") or None,
        vision_model=_env_str(env, "AUTOGENBOOK_VISION_MODEL") or None,
        vision_base_url=_normalize_base_url(_env_str(env, "AUTOGENBOOK_VISION_BASE_URL")) or None,
        vision_api_key=_env_str(env, "AUTOGENBOOK_VISION_API_KEY") or None,
        table_check_model=_env_str(env, "AUTOGENBOOK_TABLE_CHECK_MODEL") or None,
    )


@dataclass(frozen=True)
class BibSettings:
    """Bibliographic-record lookups (`engine.bibliography`).

    `lookup` is the one switch for every outbound lookup (doi.org, Crossref,
    Open Library, arXiv); off, the resolver only reads the file and, when it
    has a model, asks it. `contact` is appended to the User-Agent as
    `mailto:` (Crossref's polite pool) only when set: never a default
    address. `cache_dir` holds the HTTP and whole-file caches (None: none).
    `openalex` adds OpenAlex title search; without `openalex_api_key` (a free
    key) it shares OpenAlex's small keyless daily budget per IP address."""

    lookup: bool = True
    contact: str | None = None
    cache_dir: Path | None = None
    openalex: bool = True
    openalex_api_key: str | None = None
    timeout_s: float = 120.0  # one whole-file resolution, LLM step included


def kb_ocr_from_env(env: Mapping[str, str]) -> tuple[bool, str]:
    """`AUTOGENBOOK_KB_OCR` (default off) and `AUTOGENBOOK_KB_OCR_LANG` (default `auto`: the
    book's language, `engine.retrieval.extract.ocr_languages`): whether scanned pages are OCR'd,
    by a run's KB build and by the bibliographic-record lookup alike."""
    return _env_bool(env, "AUTOGENBOOK_KB_OCR", False), _env_str(env, "AUTOGENBOOK_KB_OCR_LANG", "auto")


def bib_settings_from_env(env: Mapping[str, str], *, lookup: bool | None = None) -> BibSettings:
    """`AUTOGENBOOK_BIB_LOOKUP` (default on), `AUTOGENBOOK_BIB_CONTACT` (default
    empty), `AUTOGENBOOK_BIB_CACHE_DIR` (default `~/.cache/autogenbook/bibliography`
    when HOME is set), `AUTOGENBOOK_BIB_OPENALEX` (default on, effective only with
    `AUTOGENBOOK_OPENALEX_API_KEY`),
    `AUTOGENBOOK_OPENALEX_API_KEY` (default none), `AUTOGENBOOK_BIB_TIMEOUT_S`
    (default 120, minimum 5). `lookup=False` (the
    `--no-bib-lookup` flag) wins."""
    contact = _env_str(env, "AUTOGENBOOK_BIB_CONTACT") or None
    if contact is not None and not re.fullmatch(r"[^@\s;()<>]+@[^@\s;()<>]+\.[^@\s;()<>]+", contact):
        raise ConfigError("AUTOGENBOOK_BIB_CONTACT must be an e-mail address")
    cache = _env_str(env, "AUTOGENBOOK_BIB_CACHE_DIR")
    if cache:
        cache_dir: Path | None = Path(cache).expanduser()
    elif _env_str(env, "HOME"):
        cache_dir = Path(env["HOME"]).expanduser() / ".cache" / "autogenbook" / "bibliography"
    else:
        cache_dir = None
    enabled = _env_bool(env, "AUTOGENBOOK_BIB_LOOKUP", True)
    return BibSettings(
        lookup=enabled if lookup is None else (enabled and lookup), contact=contact, cache_dir=cache_dir,
        # Keyless OpenAlex shares a small daily budget per IP address: once a server spends it, every
        # search answers 429 and unresolvable sources (slides, own notes) would fail instead of
        # ending `missing`. It runs only with a (free) key.
        openalex=_env_bool(env, "AUTOGENBOOK_BIB_OPENALEX", True) and bool(_env_str(env, "AUTOGENBOOK_OPENALEX_API_KEY")),
        openalex_api_key=_env_str(env, "AUTOGENBOOK_OPENALEX_API_KEY") or None,
        timeout_s=max(5.0, _env_float(env, "AUTOGENBOOK_BIB_TIMEOUT_S", 120.0)),
    )


@dataclass(frozen=True)
class PolishSettings:
    """The LLM copy-edit pass (`engine.polish`).

    `enabled` switches the in-run pass (`--no-polish`, env `AUTOGENBOOK_POLISH`);
    the deterministic typography always runs. `models` are the in-run
    copy-editors (env `AUTOGENBOOK_POLISH_MODEL`, comma-separated: the union of
    their validated edits is applied; empty: the mini model). The editor's
    on-demand proofread uses `proofread_models` (env
    `AUTOGENBOOK_PROOFREAD_MODEL`; empty: the main model). Each has its own
    reasoning effort (None: the model's default) and a hard output cap per
    request (`max_tokens`, reasoning included) - a reasoning model that runs
    away hits the cap, and that chunk is left unedited."""

    enabled: bool = True
    models: tuple[str, ...] = ()
    reasoning_effort: str | None = None
    proofread_models: tuple[str, ...] = ()
    proofread_reasoning_effort: str | None = None
    max_tokens: int = 6000
    chunk_words: int = 350


def _models(value: str) -> tuple[str, ...]:
    return tuple(dict.fromkeys(m.strip() for m in value.split(",") if m.strip()))


REVISION_MODES = ("full", "targeted")


def _choice(env: Mapping[str, str], name: str, choices: tuple[str, ...], default: str) -> str:
    value = _env_str(env, name).lower() or default
    if value not in choices:
        raise ConfigError(f"{name} must be one of {', '.join(choices)}")
    return value


def _effort(env: Mapping[str, str], name: str, default: str | None = None, *, model_default: bool = False) -> str | None:
    """A role's reasoning effort from `name` (empty: `default`). `model_default`: the role may also
    say `default`, which sends no effort (the model's own)."""
    value = _env_str(env, name).lower() or default
    allowed = (*REASONING_EFFORTS, MODEL_DEFAULT_EFFORT) if model_default else REASONING_EFFORTS
    if value is not None and value not in allowed:
        raise ConfigError(f"{name} must be one of {', '.join(allowed)}")
    return value


@dataclass(frozen=True)
class CitationCheckSettings:
    """How the citation check judges (issue #461). Stage 1 is the run's main model at `effort`
    (env `AUTOGENBOOK_CITATION_CHECK_REASONING_EFFORT`; None: the global effort, as before). With
    `two_stage` (env `AUTOGENBOOK_CITATION_CHECK_TWO_STAGE`, default off), only the pairs stage 1
    calls `partial` go to `second_model` (env `AUTOGENBOOK_CITATION_CHECK_SECOND_MODEL`) at
    `second_effort` (env `AUTOGENBOOK_CITATION_CHECK_SECOND_REASONING_EFFORT`, default `default`: the
    model's own); stage 2's `unsupported` is flagged (a major card), its `partial` is a minor
    missing-detail card. Off: the single-stage check, which flags `unsupported` only. Measured on
    the labelled set and on the bench books: docs/ENGINE_REWRITE.md A.9."""

    effort: str | None = None
    two_stage: bool = False
    second_model: str = DEFAULT_CITATION_CHECK_SECOND_MODEL
    second_effort: str | None = MODEL_DEFAULT_EFFORT
    # Stage 2's whole answer, thinking included (env `AUTOGENBOOK_CITATION_CHECK_SECOND_MAX_TOKENS`):
    # on the bench books its longest was 4,500 tokens, and two requests ran on to the 300 s timeout.
    second_max_tokens: int = DEFAULT_CITATION_CHECK_SECOND_MAX_TOKENS


def citation_check_settings_from_env(env: Mapping[str, str]) -> CitationCheckSettings:
    return CitationCheckSettings(
        effort=_effort(env, "AUTOGENBOOK_CITATION_CHECK_REASONING_EFFORT"),
        two_stage=_env_bool(env, "AUTOGENBOOK_CITATION_CHECK_TWO_STAGE", False),
        second_model=_env_str(env, "AUTOGENBOOK_CITATION_CHECK_SECOND_MODEL", DEFAULT_CITATION_CHECK_SECOND_MODEL),
        second_effort=_effort(env, "AUTOGENBOOK_CITATION_CHECK_SECOND_REASONING_EFFORT", MODEL_DEFAULT_EFFORT, model_default=True),
        second_max_tokens=max(1000, _env_int(env, "AUTOGENBOOK_CITATION_CHECK_SECOND_MAX_TOKENS", DEFAULT_CITATION_CHECK_SECOND_MAX_TOKENS)),
    )


def polish_settings_from_env(env: Mapping[str, str], *, enabled: bool = True) -> PolishSettings:
    return PolishSettings(
        enabled=enabled and _env_bool(env, "AUTOGENBOOK_POLISH", True),
        models=_models(_env_str(env, "AUTOGENBOOK_POLISH_MODEL")),
        reasoning_effort=_effort(env, "AUTOGENBOOK_POLISH_REASONING_EFFORT"),
        proofread_models=_models(_env_str(env, "AUTOGENBOOK_PROOFREAD_MODEL")),
        proofread_reasoning_effort=_effort(env, "AUTOGENBOOK_PROOFREAD_REASONING_EFFORT"),
        max_tokens=max(500, _env_int(env, "AUTOGENBOOK_POLISH_MAX_TOKENS", 6000)),
        chunk_words=max(50, _env_int(env, "AUTOGENBOOK_POLISH_CHUNK_WORDS", 350)),
    )


@dataclass(frozen=True)
class PresentationSettings:
    tex: bool = False
    pptx: bool = False
    narration: bool = False
    narration_model: str | None = None
    tts: bool = False
    tts_mode: str = "openrouter"  # openrouter | local
    tts_model: str = DEFAULT_TTS_MODEL
    tts_voice: str = "alloy"
    tts_base_url: str = DEFAULT_OPENROUTER_BASE_URL
    tts_api_key: str | None = None
    tts_local_model: str | None = None  # Coqui model name override for --presentation-tts-mode local
    tts_speaker_wavs: tuple[Path, ...] = ()  # XTTS reference recordings (AUTOGENBOOK_TTS_SPEAKER_WAV)
    exclude_slides: str = ""
    disable_general_knowledge_citation: bool = False


@dataclass(frozen=True)
class CheckSettings:
    """`--check-citations` (issue #386, A4): check the citations of the existing
    sections, as a run's final check does, and write their records and review
    issues; generate nothing. `keys`: only these sections (empty: every leaf
    with text)."""

    keys: tuple[str, ...] = ()


@dataclass(frozen=True)
class DigestSettings:
    """`--draft-digests`: draft the summary and key terms of chapters from their
    sections as they now stand (`out/digests.json`); generate nothing else.
    `keys`: only these chapters (empty: every chapter with text)."""

    keys: tuple[str, ...] = ()


@dataclass(frozen=True)
class AltTextSettings:
    """`--draft-alt-texts`: draft the text alternatives of the figures the sections place, as they
    now stand (`out/figure_alts.json`); generate nothing else. `keys`: only these figure ids."""

    keys: tuple[str, ...] = ()


@dataclass(frozen=True)
class PlanSettings:
    """`--plan-only` (issue #185): propose an outline instead of writing a
    book. Without `node_key` the whole outline (chapters, then each chapter's
    sections); with it only that node's sections, in the structure `-j` gives."""

    node_key: str | None = None
    hint_path: Path | None = None
    instruction: str = ""


@dataclass(frozen=True)
class RunConfig:
    mode: str
    input_path: Path
    out_dir: Path
    json_path: Path
    use_json: bool = False
    use_txt: bool = False
    resume: bool = False
    md_output: bool = True
    tex_output: bool = False
    tex_requested: bool = False  # LaTeX asked for explicitly: its failure fails the run
    pdf_output: bool = False
    # Word export (issue #364): the same document as the PDF, written by pandoc.
    docx_output: bool = False
    # A Word reference document whose styles (fonts, headings, captions) the .docx takes
    # (`AUTOGENBOOK_DOCX_REFERENCE`); pandoc's default styles without one.
    docx_reference: Path | None = None
    audit_enabled: bool = False
    audit_mode: str = "warn"
    fail_fast_schema: bool = False
    concurrency: int = DEFAULT_CONCURRENCY
    context_mode: str = "parallel"
    # Sub-headings inside section bodies. Off by default: the outline (the
    # graph) is the document's only structure, so the app's outline, the
    # Markdown and the PDF table of contents agree.
    body_headings: bool = False
    # Figures mined from the knowledge base are offered to the section
    # writers and placed, numbered and credited (book mode, issue #187).
    figures: bool = True
    language: str | None = None
    author: str | None = None
    max_consistency_patches: int = 3
    # Review loop (issue #249): a second revision round for any open major
    # issue, not only for a critical or major grounding/citation one.
    extended_reviews: bool = False
    # Issue #384: a JSON file of facts (`engine.assemble.ai_statement.AiUse`) from which a book
    # closes with a statement of how AI was used; None: no statement.
    ai_use: Path | None = None
    # A summary and key terms closing each chapter, a glossary before the references (book mode,
    # `--digests`): a run drafts them for the chapters it wrote, exports print `out/digests.json`.
    digests: bool = False
    # The reviewer's own reasoning effort (its review and its verification of
    # a revision; env AUTOGENBOOK_REVIEWER_REASONING_EFFORT); None: the global
    # AUTOGENBOOK_LLM_REASONING_EFFORT.
    reviewer_reasoning_effort: str | None = None
    # The section writer's own reasoning effort (env AUTOGENBOOK_WRITER_REASONING_EFFORT): every
    # request of a run that writes a section's text - the draft, each revision (the review loop's and
    # the consistency pass's) and the length adjustment. None: the global AUTOGENBOOK_LLM_REASONING_EFFORT,
    # which planning, the glossary, the citation check and its repair, the consistency report, a
    # paper's abstract and figure captions keep. The studio's copilot has its own settings.
    writer_reasoning_effort: str | None = None
    # The writer's output cap (issue #475), off by default: with `writer_token_cap_base` > 0 (env
    # AUTOGENBOOK_WRITER_TOKEN_CAP_BASE) every request that writes a section's text gets
    # max_tokens = base + `writer_token_cap_per_word` (env AUTOGENBOOK_WRITER_TOKEN_CAP_PER_WORD) x the
    # section's target words, reasoning included. A reply cut off there is not repaired: the request
    # is asked once more at `writer_length_fallback_effort` (env AUTOGENBOOK_WRITER_LENGTH_FALLBACK_EFFORT),
    # and fails the call if that is cut off too. Off: no max_tokens (the endpoint's own limit), as before.
    writer_token_cap_base: int = 0
    writer_token_cap_per_word: float = 6.0
    writer_length_fallback_effort: str = "none"
    # ...and its early stop (env AUTOGENBOOK_WRITER_WHITESPACE_RUN, 0 = off): the writing requests are
    # streamed and aborted at that many whitespace characters in a row, then asked once more at the
    # fallback effort like a reply cut off at the cap. Measured on the Czech bench book (issue #475):
    # at effort low an unescaped ASCII quote closes the JSON string early and the model then emits
    # whitespace until its limit; at effort none it did not happen.
    writer_whitespace_run: int = 0
    # The writer's plan (env AUTOGENBOOK_WRITER_PLAN, off by default; issue #475, a prototype): before
    # each draft, one request at `writer_plan_effort` (env AUTOGENBOOK_WRITER_PLAN_REASONING_EFFORT,
    # default low) plans the section in plain text (points, a worked example from the excerpts, what
    # to leave to the neighbours); the draft request then gets that plan. The thinking happens where no
    # JSON is written, so a quote cannot break a JSON string under it.
    writer_plan: bool = False
    writer_plan_effort: str = "low"
    # How the review loop revises (env AUTOGENBOOK_REVISION_MODE): "full"
    # rewrites the whole text (default); "targeted" (opt-in) asks for paragraph
    # operations the engine validates and applies, with a whole-text rewrite
    # when they would restructure most of the section. Measured (issue #249):
    # targeted was level with the whole rewrite on quality, 50-60 % of its
    # revisions fell back to a whole rewrite anyway, and the loop cost more.
    revision_mode: str = "full"
    # Citation check (issue #354, env AUTOGENBOOK_CITATION_CHECK): one request per
    # section asks whether each cited excerpt states the sentence citing it; one
    # that does not is a review issue the revision answers and the final text flags.
    citation_check: bool = True
    # ...and how it judges (issue #461): one or two stages, their models and efforts.
    citation_check_settings: CitationCheckSettings = field(default_factory=CitationCheckSettings)
    # A2b: repair an unsupported citation before the reviser sees it - re-cite from the project's
    # sources (env AUTOGENBOOK_CITATION_REPAIR). Off by default: on real runs 2 of 3 re-citations
    # were not supported by the excerpt they then cited (docs/ENGINE_REWRITE.md A.11).
    citation_repair: bool = False
    # A2b, step 2: rewrite a sentence no excerpt of the sources states to what its cited excerpt
    # says (env AUTOGENBOOK_CITATION_REWRITE). Off by default: on real runs 3 of 5 rewrites changed
    # the claim instead of narrowing or correcting it (docs/ENGINE_REWRITE.md A.11).
    citation_rewrite: bool = False
    # A5: write from quotes (env AUTOGENBOOK_WRITE_FROM_QUOTES) - a prototype, off by default: an
    # agent first selects verbatim spans of the excerpts, the engine keeps those that stand in what
    # their key names, and the writer writes from them (`engine/pipeline/quotes.py`).
    write_from_quotes: bool = False
    citation_style: str = ""  # CSL style id, "footnote" (paper), "" = default for the document type
    paper_venue: str = "arXiv"
    llm: LLMSettings = field(default_factory=LLMSettings)
    retrieval: RetrievalSettings = field(default_factory=RetrievalSettings)
    presentation: PresentationSettings = field(default_factory=PresentationSettings)
    polish: PolishSettings = field(default_factory=PolishSettings)
    bib: BibSettings = field(default_factory=BibSettings)
    plan: PlanSettings | None = None
    check: CheckSettings | None = None
    draft_digests: DigestSettings | None = None
    draft_alt_texts: AltTextSettings | None = None
    args: Mapping[str, Any] = field(default_factory=dict)

    @property
    def kb_dir(self) -> Path | None:
        return self.retrieval.kb_dir

    @classmethod
    def from_args(cls, args: argparse.Namespace, env: Mapping[str, str] | None = None) -> "RunConfig":
        env = dict(os.environ if env is None else env)
        mode = args.mode
        out_dir = Path(args.out_dir).expanduser().resolve()

        raw_input = args.input
        if mode == "presentation" and args.input is None:
            raw_input = args.presentation_input
        if mode == "paper" and args.input is None:
            raw_input = args.paper_input
        input_path = Path(raw_input or DEFAULT_INPUT_FILE[mode]).expanduser().resolve()

        json_path = Path(args.json_path or DEFAULT_STRUCTURE_FILE[mode]).expanduser()
        if not json_path.is_absolute():
            # Contract 3.1: a relative -j resolves against -o, not the cwd.
            json_path = out_dir / json_path

        llm = llm_settings_from_env(env, base_url=args.llm_base_url)
        base_url, api_key = llm.base_url, llm.api_key
        cache_dir_raw = _env_str(env, "AUTOGENBOOK_KB_EXTRACT_CACHE_DIR")
        extract_cache_dir = Path(cache_dir_raw).expanduser().resolve() if cache_dir_raw else None

        ocr, ocr_lang = kb_ocr_from_env(env)
        kb_dir = Path(args.kb_dir).expanduser().resolve() if args.kb_dir else None
        dense = _env_str(env, "AUTOGENBOOK_DENSE", "auto").lower()
        if dense not in {"auto", "remote", "local", "none"}:
            raise ConfigError("AUTOGENBOOK_DENSE must be one of auto, remote, local, none")
        rerank = _env_str(env, "AUTOGENBOOK_RERANK", "remote").lower()
        if rerank not in {"none", "remote", "llm"}:
            raise ConfigError("AUTOGENBOOK_RERANK must be one of none, remote, llm")
        embed = embedding_endpoint(env, llm)
        embed_base_url, embed_api_key = embed.base_url, embed.api_key
        rerank_base_url = _env_str(env, "AUTOGENBOOK_RERANK_BASE_URL", base_url)
        rerank_api_key = _env_str(env, "AUTOGENBOOK_RERANK_API_KEY") or api_key
        retrieval = RetrievalSettings(
            kb_dir=kb_dir,
            rebuild_kb=bool(args.rebuild_kb),
            extract_cache_dir=extract_cache_dir,
            ocr=ocr,
            ocr_lang=ocr_lang,
            chunk_tokens=max(50, _env_int(env, "AUTOGENBOOK_CHUNK_TOKENS", 400)),
            dense=dense,
            embed_model=embed.model,
            embed_base_url=embed_base_url,
            embed_api_key=embed_api_key,
            embed_dedicated=_dedicated(embed_api_key, embed_base_url, api_key, base_url),
            embed_key_dedicated=embed_api_key != api_key,
            embed_concurrency=max(1, _env_int(env, "AUTOGENBOOK_EMBED_CONCURRENCY", 8)),
            rerank=rerank,
            rerank_model=_env_str(env, "AUTOGENBOOK_RERANK_MODEL", DEFAULT_RERANK_MODEL),
            rerank_base_url=rerank_base_url,
            rerank_api_key=rerank_api_key,
            rerank_dedicated=_dedicated(rerank_api_key, rerank_base_url, api_key, base_url),
            rerank_key_dedicated=rerank_api_key != api_key,
            enable_web=bool(args.enable_web_rag),
            tavily_api_key=_env_str(env, "TAVILY_API_KEY") or None,
            web_k=max(1, int(args.web_rag_k)),
        )

        concurrency = args.concurrency
        if concurrency is None:
            concurrency = _env_int(env, "AUTOGENBOOK_CONCURRENCY", DEFAULT_CONCURRENCY)
        if concurrency < 1:
            raise ConfigError("--concurrency must be at least 1")

        # Output toggles, same semantics as the old Markdown-first book path:
        # .tex/.pdf only with --export-tex (paper: always unless --no-tex/--no-pdf;
        # presentation: its own --presentation-tex/--presentation-pptx flags).
        md_output = not args.no_md
        if mode == "book":
            tex_output = bool(args.export_tex) and not args.no_tex
            pdf_output = bool(args.export_tex) and not args.no_pdf
        elif mode == "paper":
            tex_output = not args.no_tex or bool(args.export_tex)
            pdf_output = not args.no_pdf
            if pdf_output:
                tex_output = True
        else:
            tex_output = bool(args.presentation_tex)
            pdf_output = bool(args.presentation_tex) and not args.no_pdf
        docx_output = bool(getattr(args, "export_docx", False)) and mode in ("book", "paper")
        docx_reference = None
        if docx_output and _env_str(env, "AUTOGENBOOK_DOCX_REFERENCE"):
            # Absolute: pandoc runs in the output directory.
            docx_reference = Path(_env_str(env, "AUTOGENBOOK_DOCX_REFERENCE")).expanduser().resolve()
            if not docx_reference.is_file():
                raise ConfigError(f"AUTOGENBOOK_DOCX_REFERENCE names no file: {docx_reference}")
        # Book --export-tex and presentation --presentation-tex are explicit; a
        # paper's .tex is a default by-product unless --export-tex asks for it.
        tex_requested = tex_output and (mode != "paper" or bool(args.export_tex))

        if mode == "book":
            audit_enabled = bool(args.audit_book) and args.audit_book_mode != "off"
            audit_mode = args.audit_book_mode
        else:
            audit_mode = args.audit_mode
            audit_enabled = audit_mode != "off" and (args.audit is not False)

        presentation = PresentationSettings(
            tex=bool(args.presentation_tex),
            pptx=bool(args.presentation_pptx),
            narration=bool(args.presentation_narration or args.presentation_tts),
            narration_model=args.presentation_narration_model,
            tts=bool(args.presentation_tts),
            tts_mode=args.presentation_tts_mode,
            tts_model=args.presentation_tts_model or _env_str(env, "AUTOGENBOOK_TTS_MODEL", DEFAULT_TTS_MODEL),
            tts_voice=_env_str(env, "OPENROUTER_TTS_VOICE", "alloy"),
            tts_base_url=_env_str(env, "AUTOGENBOOK_TTS_BASE_URL", base_url),
            tts_api_key=_env_str(env, "AUTOGENBOOK_TTS_API_KEY") or api_key,
            tts_local_model=_env_str(env, "AUTOGENBOOK_TTS_LOCAL_MODEL") or None,
            tts_speaker_wavs=tuple(
                Path(p).expanduser() for p in _env_str(env, "AUTOGENBOOK_TTS_SPEAKER_WAV").split(",") if p.strip()
            ),
            exclude_slides=args.presentation_exclude_slides or "",
            disable_general_knowledge_citation=bool(args.disable_general_knowledge_citation),
        )

        plan: PlanSettings | None = None
        if getattr(args, "plan_only", False):
            if mode != "book":
                raise ConfigError("--plan-only is a book-mode option")
            plan = PlanSettings(
                node_key=(args.plan_node or "").strip() or None,
                hint_path=Path(args.plan_hint).expanduser().resolve() if args.plan_hint else None,
                instruction=(args.plan_instruction or "").strip(),
            )
            if plan.node_key and not args.use_json:
                raise ConfigError("--plan-node needs the current structure: pass -j and --use-json")

        check: CheckSettings | None = None
        if getattr(args, "check_citations", False):
            if mode != "book":
                raise ConfigError("--check-citations is a book-mode option")
            check = CheckSettings(keys=tuple(k.strip() for k in (args.check_keys or "").split(",") if k.strip()))

        draft_digests: DigestSettings | None = None
        if getattr(args, "draft_digests", False):
            if mode != "book":
                raise ConfigError("--draft-digests is a book-mode option")
            if check is not None or plan is not None:
                raise ConfigError("--draft-digests cannot be combined with --check-citations or --plan-only")
            draft_digests = DigestSettings(keys=tuple(k.strip() for k in (args.digest_keys or "").split(",") if k.strip()))
        draft_alt_texts: AltTextSettings | None = None
        if getattr(args, "draft_alt_texts", False):
            if mode != "book":
                raise ConfigError("--draft-alt-texts is a book-mode option")
            if check is not None or plan is not None or draft_digests is not None:
                raise ConfigError("--draft-alt-texts cannot be combined with another check or draft mode")
            draft_alt_texts = AltTextSettings(keys=tuple(k.strip() for k in (args.figure_keys or "").split(",") if k.strip()))
        if getattr(args, "figure_keys", None) and draft_alt_texts is None:
            raise ConfigError("--figure-keys needs --draft-alt-texts")
        if getattr(args, "digest_keys", None) and draft_digests is None:
            raise ConfigError("--digest-keys needs --draft-digests")
        if getattr(args, "digests", False) and mode != "book":
            raise ConfigError("--digests is a book-mode option")

        language = (args.language or "").strip().lower() or None
        author = _env_str(env, "AUTOGENBOOK_BOOK_AUTHOR") or None

        serial: dict[str, Any] = {}
        for key, value in vars(args).items():
            serial[key] = str(value) if isinstance(value, Path) else value
        return cls(
            mode=mode,
            input_path=input_path,
            out_dir=out_dir,
            json_path=json_path,
            use_json=bool(args.use_json),
            use_txt=bool(args.use_txt),
            resume=bool(args.resume),
            md_output=md_output,
            tex_output=tex_output,
            tex_requested=tex_requested,
            pdf_output=pdf_output,
            docx_output=docx_output,
            docx_reference=docx_reference,
            audit_enabled=audit_enabled,
            audit_mode=audit_mode,
            fail_fast_schema=bool(args.fail_fast_schema),
            concurrency=int(concurrency),
            context_mode=args.context_mode,
            body_headings=bool(getattr(args, "body_headings", False)) or _env_bool(env, "AUTOGENBOOK_BODY_HEADINGS", False),
            figures=not bool(getattr(args, "no_figures", False)) and _env_bool(env, "AUTOGENBOOK_FIGURES", True),
            language=language,
            author=author,
            max_consistency_patches=max(0, _env_int(env, "AUTOGENBOOK_CONSISTENCY_MAX_PATCHES", 3)),
            extended_reviews=bool(getattr(args, "extended_reviews", False)) or _env_bool(env, "AUTOGENBOOK_EXTENDED_REVIEWS", False),
            ai_use=Path(args.ai_use) if getattr(args, "ai_use", None) else None,
            digests=bool(getattr(args, "digests", False)),
            reviewer_reasoning_effort=_effort(env, "AUTOGENBOOK_REVIEWER_REASONING_EFFORT"),
            writer_reasoning_effort=_effort(env, "AUTOGENBOOK_WRITER_REASONING_EFFORT"),
            writer_token_cap_base=max(0, _env_int(env, "AUTOGENBOOK_WRITER_TOKEN_CAP_BASE", 0)),
            writer_token_cap_per_word=max(0.0, _env_float(env, "AUTOGENBOOK_WRITER_TOKEN_CAP_PER_WORD", 6.0)),
            writer_length_fallback_effort=_effort(env, "AUTOGENBOOK_WRITER_LENGTH_FALLBACK_EFFORT", "none") or "none",
            writer_whitespace_run=max(0, _env_int(env, "AUTOGENBOOK_WRITER_WHITESPACE_RUN", 0)),
            writer_plan=_env_bool(env, "AUTOGENBOOK_WRITER_PLAN", False),
            writer_plan_effort=_effort(env, "AUTOGENBOOK_WRITER_PLAN_REASONING_EFFORT", "low", model_default=True) or "low",
            revision_mode=_choice(env, "AUTOGENBOOK_REVISION_MODE", REVISION_MODES, "full"),
            citation_check=_env_bool(env, "AUTOGENBOOK_CITATION_CHECK", True),
            citation_check_settings=citation_check_settings_from_env(env),
            citation_repair=_env_bool(env, "AUTOGENBOOK_CITATION_REPAIR", False),
            citation_rewrite=_env_bool(env, "AUTOGENBOOK_CITATION_REWRITE", False),
            write_from_quotes=_env_bool(env, "AUTOGENBOOK_WRITE_FROM_QUOTES", False),
            citation_style=args.citation_style,
            paper_venue=args.paper_venue,
            llm=llm,
            retrieval=retrieval,
            presentation=presentation,
            polish=polish_settings_from_env(env, enabled=not getattr(args, "no_polish", False)),
            bib=bib_settings_from_env(env, lookup=not getattr(args, "no_bib_lookup", False)),
            plan=plan,
            check=check,
            draft_digests=draft_digests,
            draft_alt_texts=draft_alt_texts,
            args=serial,
        )

    def describe(self) -> dict[str, Any]:
        """JSON-safe summary for run_meta.json (no secrets)."""
        out: dict[str, Any] = {}
        for f in fields(self):
            value = getattr(self, f.name)
            if f.name in {"plan", "check", "draft_digests", "draft_alt_texts", "citation_check_settings"}:
                out[f.name] = None if value is None else {k.name: _json_safe(getattr(value, k.name)) for k in fields(value)}
            elif f.name in {"llm", "retrieval", "presentation", "polish", "bib"}:
                out[f.name] = {
                    k.name: _json_safe(getattr(value, k.name))
                    for k in fields(value)
                    if "api_key" not in k.name and k.name != "contact"
                }
            elif f.name == "args":
                continue
            else:
                out[f.name] = str(value) if isinstance(value, Path) else value
        return out
