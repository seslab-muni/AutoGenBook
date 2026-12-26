"""A5: write from quotes, a prototype behind `write_from_quotes` (off by default).

Before a section is drafted, an agent selects the spans of the retrieved excerpts the section will
use, each copied from the excerpt of one cite key. The engine keeps only a quote that stands
verbatim (up to whitespace, case, typographic quotes and dashes) in what that key names: the
excerpt the writer was shown, or the chunk or the page it cites in the knowledge base. The writer
then writes from the kept quotes and cites each one's key; the run's citation check judges the
result as it judges any draft.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any

from engine.agents.models import SelectedQuote
from engine.pipeline.support import Excerpts

# A quote shorter than this says too little to be checked against its source.
MIN_QUOTE_CHARS = 20
MAX_QUOTES = 24
_FOLD = str.maketrans({
    "“": '"', "”": '"', "„": '"', "«": '"', "»": '"',
    "‘": "'", "’": "'", "‚": "'", "–": "-", "—": "-", "‑": "-", "­": None,
})
_SPACE_RE = re.compile(r"\s+")
_EDGE = " \t\n\"'.,;:…-"


def normalize(text: str) -> str:
    """Text compared as a quote: compatibility forms (ligatures), typographic quotes and dashes
    folded, soft hyphens dropped, whitespace collapsed, case folded."""
    folded = unicodedata.normalize("NFKC", text).translate(_FOLD)
    return _SPACE_RE.sub(" ", folded).strip().casefold()


@dataclass
class QuoteCheck:
    kept: list[SelectedQuote] = field(default_factory=list)
    # (quote, why): `unknown key` (no excerpt of the section and no knowledge-base text has it),
    # `too short`, `not verbatim` (not in what its key names), `duplicate`.
    dropped: list[tuple[SelectedQuote, str]] = field(default_factory=list)

    def to_json(self) -> dict[str, Any]:
        return {
            "kept": [q.model_dump() for q in self.kept],
            "dropped": [{**q.model_dump(), "why": why} for q, why in self.dropped],
        }


def check_quotes(quotes: list[SelectedQuote], excerpts: Excerpts) -> QuoteCheck:
    """The quotes that stand verbatim in what their key names (deterministic, no model)."""
    out = QuoteCheck()
    seen: set[tuple[str, str]] = set()
    for quote in quotes[:MAX_QUOTES]:
        key = quote.key.strip().strip("[]")
        text = normalize(quote.quote).strip(_EDGE)
        if len(text) < MIN_QUOTE_CHARS:
            out.dropped.append((quote, "too short"))
            continue
        sources = [s for s in (excerpts.shown(key), excerpts.whole(key)) if s]
        if not sources:
            out.dropped.append((quote, "unknown key"))
            continue
        if not any(text in normalize(source) for source in sources):
            out.dropped.append((quote, "not verbatim"))
            continue
        if (key, text) in seen:
            out.dropped.append((quote, "duplicate"))
            continue
        seen.add((key, text))
        out.kept.append(SelectedQuote(key=key, quote=quote.quote.strip(), point=quote.point.strip()))
    return out


def format_quotes(quotes: list[SelectedQuote]) -> str:
    """The writer's evidence: each kept quote under its cite key."""
    if not quotes:
        return "(none)"
    lines = []
    for number, quote in enumerate(quotes, start=1):
        point = f" (for: {quote.point})" if quote.point else ""
        lines.append(f"Q{number} [{quote.key}]{point}\n<<<\n{quote.quote}\n>>>")
    return "\n\n".join(lines)
