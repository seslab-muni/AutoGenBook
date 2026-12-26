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
    "\u201c": '"', "\u201d": '"', "\u201e": '"', "\u00ab": '"', "\u00bb": '"',
    "\u2018": "'", "\u2019": "'", "\u201a": "'", "\u00ad": None,
    **{dash: "-" for dash in "\u2010\u2011\u2012\u2013\u2014\u2015\u2212"},
})
_SPACE_RE = re.compile(r"\s+")
_EDGE = " \t\n\"'.,;:-"


def normalize(text: str) -> str:
    """Text compared as a quote: compatibility forms (ligatures), typographic quotes and dashes
    folded, soft hyphens dropped, whitespace collapsed, case folded."""
    # Folded before NFKC as well as after: NFKC maps some dashes onto others (U+2011 to U+2010).
    folded = unicodedata.normalize("NFKC", text.translate(_FOLD)).translate(_FOLD)
    return _SPACE_RE.sub(" ", folded).strip().casefold()


@dataclass
class QuoteCheck:
    kept: list[SelectedQuote] = field(default_factory=list)
    # (quote, why): `unknown key` (no excerpt of the section and no knowledge-base text has it),
    # `too short`, `not verbatim` (not in what its key names, as whole words), `duplicate`, `over limit`.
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
    out.dropped.extend((quote, "over limit") for quote in quotes[MAX_QUOTES:])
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
        if not any(_whole_words_in(text, normalize(source)) for source in sources):
            out.dropped.append((quote, "not verbatim"))
            continue
        if (key, text) in seen:
            out.dropped.append((quote, "duplicate"))
            continue
        seen.add((key, text))
        out.kept.append(SelectedQuote(key=key, quote=quote.quote.strip(), point=quote.point.strip()))
    return out


def _whole_words_in(quote: str, source: str) -> bool:
    """Whether `quote` stands in `source` from a word's start to a word's end (no fragment of a word)."""
    start = source.find(quote)
    while start != -1:
        end = start + len(quote)
        before = source[start - 1] if start else " "
        after = source[end] if end < len(source) else " "
        if not (before.isalnum() and quote[0].isalnum()) and not (after.isalnum() and quote[-1].isalnum()):
            return True
        start = source.find(quote, start + 1)
    return False


def format_quotes(quotes: list[SelectedQuote]) -> str:
    """The writer's evidence: each kept quote under its cite key."""
    if not quotes:
        return "(none)"
    lines = []
    for number, quote in enumerate(quotes, start=1):
        point = f" (for: {quote.point})" if quote.point else ""
        lines.append(f"Q{number} [{quote.key}]{point}\n<<<\n{quote.quote}\n>>>")
    return "\n\n".join(lines)
