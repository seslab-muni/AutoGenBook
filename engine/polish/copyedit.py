"""The LLM copy-edit pass: masked paragraphs in, validated minimal edits out.

`copyedit(text, ...)` masks the protected spans (`⟦n⟧` tokens), splits the
section into chunks of whole paragraphs (about `chunk_words` words each, so
one request stays short and a runaway reasoning model loses one chunk, not
the section), asks each copy-editor model for an edit list
(`polish/copyedit` prompt, `CopyEdits` schema), validates every edit
(`engine.polish.edits.plan_edits`) and applies the accepted ones.

Several models (`PolishSettings.models`) run on the same chunks; their edit
lists are merged in model order before validation, so an edit that overlaps
an earlier model's accepted edit is rejected (`overlap`). A chunk whose
request fails (schema, output cap, provider error) contributes no edits and
is reported in `failed_chunks`; cancellation propagates. Nothing here writes
files: the caller decides what to keep (the pipeline's `polish` stage, the
API's proofread suggestion).
"""

from __future__ import annotations

import asyncio
import hashlib
from dataclasses import dataclass, field
from typing import Any

from engine.agents.base import Agent
from engine.agents.models import CopyEdit, CopyEdits
from engine.assemble.citations import CitationIndex
from engine.errors import EngineError
from engine.llm.client import LLMClient
from engine.polish.edits import EditPlan, apply_plan, plan_edits, split_paragraphs
from engine.polish.protect import MaskError, TokenStyle, mask
from engine.spec.language import language_name

COPYEDIT = Agent("polish/copyedit", CopyEdits, "polish.copyedit", temperature=0.0)

_VARIANT_RULES = {
    "GB": "- spelling: British (`-ise`, `-our`, `-re`, `-ll-`), used consistently;",
    "US": "- spelling: American (`-ize`, `-or`, `-er`, `-l-`), used consistently;",
}


@dataclass
class PolishOutcome:
    text: str
    plan: EditPlan
    models: list[str]
    failed_chunks: list[dict[str, Any]] = field(default_factory=list)
    errors: list[BaseException] = field(default_factory=list, repr=False)
    requests: int = 0
    # Copy-editors the endpoint does not offer -> the model that edited in their place.
    replaced: dict[str, str] = field(default_factory=dict)

    @property
    def all_failed(self) -> bool:
        """Every request failed: nothing was checked at all."""
        return self.requests > 0 and len(self.errors) == self.requests

    @property
    def changed(self) -> bool:
        return bool(self.plan.accepted)

    def report(self) -> dict[str, Any]:
        """What `section_polish/<key>.json` stores."""
        return {"models": self.models, **self.plan.to_dict(), "failed_chunks": self.failed_chunks}


def chunks(paragraphs: list[str], chunk_words: int) -> list[tuple[int, int]]:
    """`[start, end)` paragraph ranges of about `chunk_words` words each
    (a longer paragraph is a chunk of its own)."""
    out: list[tuple[int, int]] = []
    start, words = 0, 0
    for i, paragraph in enumerate(paragraphs):
        n = len(paragraph.split())
        if i > start and words + n > chunk_words:
            out.append((start, i))
            start, words = i, 0
        words += n
    if start < len(paragraphs):
        out.append((start, len(paragraphs)))
    return out


def _boundary(*texts: str) -> str:
    """A delimiter code that occurs in none of the texts it delimits. Derived
    from the texts (a text cannot contain its own digest), so the same input
    gives the same prompt: runs replay and resume deterministically."""
    seed = "\x1f".join(texts).encode("utf-8")
    for attempt in range(1000):
        boundary = hashlib.sha256(seed + str(attempt).encode()).hexdigest()[:8]
        if not any(boundary in t for t in texts):
            return boundary
    raise EngineError("no delimiter code fits the text")


async def copyedit(
    text: str,
    *,
    language: str,
    llm: LLMClient,
    models: tuple[str, ...],
    variant: str = "GB",
    glossary: str = "",
    index: CitationIndex | None = None,
    reasoning_effort: str | None = None,
    max_tokens: int = 6000,
    chunk_words: int = 350,
    node_key: str | None = None,
) -> PolishOutcome:
    """Copy-edit `text`; returns the polished text and the edit plan.
    `models` empty: the client's mini model."""
    try:
        masked = mask(text, index, style=TokenStyle.BRACKET)
    except MaskError as exc:
        raise EngineError(f"cannot copy-edit this text: {exc}") from exc
    paragraphs = split_paragraphs(masked.text)
    ranges = [(a, b) for a, b in chunks(paragraphs, chunk_words) if any(p.strip() for p in paragraphs[a:b])]
    names = list(models) or [llm.settings.resolve("mini")]
    glossary_text = glossary.strip() or "(none)"
    values_base = {
        "language_name": language_name(language, variant),
        "variant_rule": _VARIANT_RULES.get(variant, "") if language == "en" else "",
        "glossary": glossary_text,
    }

    async def one(model: str, start: int, end: int) -> list[CopyEdit] | BaseException:
        block = "\n\n".join(f"[{i}] {paragraphs[i - 1]}" for i in range(start + 1, end + 1))
        values = {**values_base, "boundary": _boundary(block, glossary_text), "paragraphs": block}
        try:
            result = await COPYEDIT.run(
                llm, values, node_key=node_key, model=model, max_tokens=max_tokens, reasoning_effort=reasoning_effort,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - a failed chunk is left unedited
            return exc
        # Paragraph numbers outside this chunk would let a model edit text it was not shown.
        return [e for e in result.edits if start < e.p <= end] + [
            CopyEdit(p=0, find=e.find, replace=e.replace, type=e.type) for e in result.edits if not start < e.p <= end
        ]

    jobs = [(model, a, b) for model in names for a, b in ranges]
    results = await asyncio.gather(*(one(*job) for job in jobs))
    edits: list[CopyEdit] = []
    failed: list[dict[str, Any]] = []
    errors: list[BaseException] = []
    for (model, a, b), result in zip(jobs, results):
        if isinstance(result, BaseException):
            errors.append(result)
            failed.append({"model": model, "paragraphs": [a + 1, b], "error": f"{type(result).__name__}: {str(result)[:300]}"})
        else:
            edits += result
    plan = plan_edits(text, masked, edits)
    # A copy-editor the endpoint does not offer was answered by the main model (`LLMClient.in_place_of`).
    replaced = {name: used for name in names if (used := llm.in_place_of(name)) != name}
    used_names = list(dict.fromkeys(replaced.get(name, name) for name in names))
    return PolishOutcome(apply_plan(text, plan, index), plan, used_names, failed, errors, len(jobs), replaced)
