"""`engine.proofread(request, sink) -> ReviseResult`: proofread one section's
existing text in-process (issue #200, the editor's on-demand proofread).

Like `engine.revise` there is no run directory and nothing is written: the
result is a suggestion the caller shows and the author accepts hunk by hunk.
The hunks come from two sources, both over `body_markdown`:

- the deterministic typography rules (`engine.polish.typography`), kind
  `typography`;
- the LLM copy-edit (`engine.polish.copyedit`): validated minimal edits, each
  one hunk with the editor's kind (`grammar`, `spelling`, `punctuation`,
  `wording`, `terminology`).

A typography hunk that overlaps a copy-edit hunk is dropped (the copy-edit
saw the original text there). `scope="range"` proofreads only the resolved
anchor's text; everything outside it is unchanged by construction. Errors are
typed like `revise`'s (`ReviseError` subclasses carrying the usage spent).
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any

import httpx

from engine.config import LLMSettings, is_openrouter
from engine.errors import AnchorOrphaned, InputError, ReviseConfigError, ReviseError
from engine.events import EventSink
from engine.llm.usage import UsageLedger
from engine.polish.copyedit import copyedit
from engine.polish.typography import normalize as normalize_typography
from engine.revision import ACCEPTED_ANCHOR_LEVELS, ReviseClientPool, ReviseResult, Scope, _typed, interactive_client
from engine.polish.protect import protected_spans
from engine.spec.language import detect_language, normalize_language, text_variant
from engine.util.anchors import resolve_anchor_detailed
from engine.util.textdiff import Hunk, apply_hunks, diff_hunks

TYPOGRAPHY = "typography"


@dataclass(frozen=True)
class ProofreadRequest:
    body_markdown: str
    scope: Scope = "section"
    anchor: dict[str, Any] | None = None  # required for scope="range" (engine.util.anchors)
    language: str | None = None  # a code or tag (`cs`, `en-US`); None = detected from the text
    glossary: str = ""
    llm: LLMSettings = field(default_factory=LLMSettings)
    # Copy-editors; empty = the settings' main model, which also edits for one the endpoint does not offer.
    models: tuple[str, ...] = ()
    reasoning_effort: str | None = None
    max_tokens: int = 6000
    chunk_words: int = 350
    allow_fuzzy_anchor: bool = False


def _validate(request: ProofreadRequest) -> None:
    if request.scope not in ("section", "range"):
        raise InputError(f"unknown scope {request.scope!r} (expected 'section' or 'range')")
    if not request.body_markdown.strip():
        raise InputError("the section is empty; there is nothing to proofread")
    if request.scope == "range" and not (isinstance(request.anchor, dict) and str(request.anchor.get("quote") or "").strip()):
        raise InputError("a range proofread needs an anchor with a quote")
    if not request.llm.api_key and is_openrouter(request.llm.base_url):
        raise ReviseConfigError("no API key is configured for the LLM endpoint (OPENROUTER_API_KEY or AUTOGENBOOK_LLM_API_KEY)")


def _merge(typography: list[Hunk], edits: list[tuple[Hunk, str]]) -> list[tuple[Hunk, str]]:
    kept = [(h, TYPOGRAPHY) for h in typography if not any(h.start < e.end and e.start < h.end or h.start == e.start for e, _k in edits)]
    return sorted(kept + edits, key=lambda item: item[0].start)


async def proofread(
    request: ProofreadRequest,
    sink: EventSink,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
    pool: ReviseClientPool | None = None,
) -> ReviseResult:
    """Proofread one section (or one range of it); see the module docstring."""
    _validate(request)
    ledger = UsageLedger(None)
    try:
        async with interactive_client(request.llm, sink, ledger, transport=transport, pool=pool) as llm:
            return await _proofread(request, sink, llm, ledger)
    except asyncio.CancelledError:
        sink.emit("revise", "Proofread cancelled", level="warning", payload={"phase": "cancelled", "usage": ledger.totals()})
        raise
    except Exception as exc:
        typed = _typed(exc, ledger.totals(), request.llm.model)
        if typed is None or typed is exc:
            raise
        raise typed from exc


async def _proofread(request: ProofreadRequest, sink: EventSink, llm, ledger: UsageLedger) -> ReviseResult:  # noqa: ANN001
    original = request.body_markdown
    anchor: dict[str, Any] | None = None
    start, end = 0, len(original)
    if request.scope == "range":
        assert request.anchor is not None
        anchor, level = resolve_anchor_detailed(original, request.anchor)
        if anchor["start"] is None or (level not in ACCEPTED_ANCHOR_LEVELS and not request.allow_fuzzy_anchor):
            raise AnchorOrphaned(str(request.anchor.get("quote") or ""))
        start, end = anchor["start"], anchor["end"]
    # A range that cuts a formula or a code span is widened to the whole span, so
    # its fragment is masked as protected; hunks outside the range are dropped below.
    limit = (start, end)
    for span in protected_spans(original):
        if span.start < end and start < span.end:
            start, end = min(start, span.start), max(end, span.end)
    target = original[start:end]
    language = normalize_language(request.language) or detect_language(original)
    sink.emit("revise", "Proofreading", payload={"phase": "start", "scope": request.scope})
    outcome = await copyedit(
        target, language=language, variant=text_variant(request.language, original), llm=llm,
        models=request.models or (request.llm.resolve("main"),), glossary=request.glossary,
        reasoning_effort=request.reasoning_effort, max_tokens=request.max_tokens, chunk_words=request.chunk_words,
    )
    warnings = [f'The LLM endpoint does not offer the model "{name}"; proofread with "{used}"'
                for name, used in outcome.replaced.items()]
    warnings += [f"{f['model']}: paragraphs {f['paragraphs'][0]}-{f['paragraphs'][1]} were not proofread ({f['error'][:120]})"
                 for f in outcome.failed_chunks]
    if outcome.errors and outcome.all_failed:
        raise outcome.errors[0]  # nothing was proofread: the call failed (typed by `proofread`)
    sink.emit("diff", "Computing the changes", payload={"phase": "start"})
    typography = diff_hunks(target, normalize_typography(target, language))
    merged = _merge(typography, [(e.hunk, e.kind) for e in outcome.plan.accepted])
    merged = [(h, k) for h, k in merged if limit[0] <= h.start + start and h.end + start <= limit[1]]
    hunks = [Hunk(h.start + start, h.end + start, h.removed, h.added) for h, _kind in merged]
    replacement = apply_hunks(original, hunks)
    if not (replacement.startswith(original[: limit[0]]) and replacement.endswith(original[limit[1] :])):
        raise ReviseError("internal error: text outside the selected range changed")
    usage = ledger.totals()
    sink.emit("diff", f"{len(hunks)} change(s)", payload={"phase": "done", "hunks": len(hunks)})
    sink.emit("revise", "Proofread ready", payload={"phase": "done", "hunks": len(hunks), "total_tokens": usage["total_tokens"]})
    return ReviseResult(
        replacement_markdown=replacement,
        original_markdown=original,
        hunks=hunks,
        summary="",
        changes_made=[],
        usage=usage,
        scope=request.scope,
        anchor=anchor,
        model=", ".join(outcome.models),
        warnings=warnings,
        hunk_kinds=[kind for _h, kind in merged],
    )
