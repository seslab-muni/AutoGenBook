"""Spans of a section body that language passes must never change.

Everything a reader does not read as prose is protected: code (the citation
module's own `CODE_RE`, so both agree on what code is), math (pandoc's
`tex_math_dollars` and `tex_math_single_backslash` forms), citation markers
(`find_citations`, so a marker the engine cites is exactly a marker this
module protects), figures (`![caption](target)`, `[fig:<id>]`), links and
bare URLs, raw HTML (tags and comments), heading lines and table rows.

`mask` replaces each protected span with one opaque token and returns what
`unmask` needs to put the spans back byte for byte:

* `PUA` tokens (one Private Use Area character per span) are for the
  deterministic rules: a single non-word character, so no regex over prose can
  match inside or across it;
* `BRACKET` tokens (`⟦n⟧`) are for a language model: visible, short, and
  cheap to check (an edit must keep the same tokens in the same order).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum

from engine.assemble.citations import CODE_RE, CitationIndex, find_citations

# `$$...$$` first, then `$...$` the way pandoc reads it: the opening `$` is not
# followed by a space, the closing one is not preceded by a space nor followed
# by a digit; `\(...\)` and `\[...\]` (tex_math_single_backslash).
_MATH_RES = (
    re.compile(r"\$\$.+?\$\$", re.DOTALL),
    re.compile(r"(?<![\\$])\$(?![\s$])(?:\\.|[^$\\\n])+?(?<![\s\\])\$(?!\d)"),
    re.compile(r"\\\((?:.|\n)+?\\\)"),
    re.compile(r"\\\[(?:.|\n)+?\\\]"),
)
_FIGURE_RES = (
    re.compile(r"!\[[^\]\n]*\]\([^)\n]*\)(?:\{[^}\n]*\})?"),  # image / `![caption](fig:<id>)`
    re.compile(r"\[fig:[^\]\s]+\]"),  # figure reference `[fig:<id>]`
)
_LINK_RES = (
    re.compile(r"\[[^\]\n]+\]\([^)\n]+\)"),  # inline link
    re.compile(r"<(?:https?|ftp|mailto):[^>\s]+>"),  # autolink
    re.compile(r"\b(?:https?|ftp)://[^\s<>()\[\]\"„“”…]*[^\s<>()\[\]\"„“”….,;:!?']"),  # bare URL
)
_HTML_RES = (
    re.compile(r"<!--.*?-->", re.DOTALL),
    re.compile(r"</?[A-Za-z][A-Za-z0-9-]*(?:\s[^<>\n]*)?/?>"),
)
_LINE_RES = (
    re.compile(r"^[ \t]{0,3}#{1,6}(?:[ \t].*)?$", re.MULTILINE),  # ATX heading
    re.compile(r"^[ \t]*\|.*$", re.MULTILINE),  # pipe-table row
)

PUA_BASE = 0xE000
PUA_LIMIT = 0xF8FF - PUA_BASE + 1
_PUA_RE = re.compile("[-]")
_BRACKET_TOKEN_RE = re.compile(r"⟦(\d+)⟧")


class TokenStyle(Enum):
    PUA = "pua"
    BRACKET = "bracket"


@dataclass(frozen=True)
class Span:
    start: int
    end: int


@dataclass(frozen=True)
class Masked:
    """A masked text and the protected spans its tokens stand for (token `i`
    is `spans[i]`, in document order)."""

    text: str
    spans: tuple[str, ...]
    style: TokenStyle

    def token(self, i: int) -> str:
        return chr(PUA_BASE + i) if self.style is TokenStyle.PUA else f"⟦{i}⟧"

    def tokens_in(self, text: str) -> list[int]:
        """The span indexes of the tokens occurring in `text`, in order."""
        if self.style is TokenStyle.PUA:
            return [ord(ch) - PUA_BASE for ch in _PUA_RE.findall(text)]
        return [int(n) for n in _BRACKET_TOKEN_RE.findall(text)]


class MaskError(ValueError):
    """A text cannot be masked (it already contains token characters, or has
    more protected spans than tokens)."""


def protected_spans(text: str, index: CitationIndex | None = None) -> list[Span]:
    """Protected spans of `text`, sorted, non-overlapping (overlaps merged)."""
    raw: list[tuple[int, int]] = [(m.start(), m.end()) for m in CODE_RE.finditer(text)]
    raw += [(m.start, m.end) for m in find_citations(text, index)]
    for rx in (*_MATH_RES, *_FIGURE_RES, *_LINK_RES, *_HTML_RES, *_LINE_RES):
        raw += [(m.start(), m.end()) for m in rx.finditer(text) if m.end() > m.start()]
    raw.sort()
    merged: list[Span] = []
    for start, end in raw:
        if merged and start < merged[-1].end:
            if end > merged[-1].end:
                merged[-1] = Span(merged[-1].start, end)
            continue
        merged.append(Span(start, end))
    return merged


def mask(text: str, index: CitationIndex | None = None, *, style: TokenStyle = TokenStyle.PUA) -> Masked:
    if _PUA_RE.search(text) or (style is TokenStyle.BRACKET and _BRACKET_TOKEN_RE.search(text)):
        raise MaskError("the text already contains mask tokens")
    spans = protected_spans(text, index)
    if style is TokenStyle.PUA and len(spans) > PUA_LIMIT:
        raise MaskError(f"too many protected spans ({len(spans)})")
    parts: list[str] = []
    pos = 0
    holder = Masked("", (), style)
    for i, span in enumerate(spans):
        parts += [text[pos : span.start], holder.token(i)]
        pos = span.end
    parts.append(text[pos:])
    return Masked("".join(parts), tuple(text[s.start : s.end] for s in spans), style)


def unmask(masked: Masked, text: str) -> str:
    """Put the protected spans back. Every token must occur exactly once, in
    order; anything else raises `MaskError` (the caller keeps the original)."""
    if masked.tokens_in(text) != list(range(len(masked.spans))):
        raise MaskError("protected spans were removed, duplicated or reordered")
    if masked.style is TokenStyle.PUA:
        return _PUA_RE.sub(lambda m: masked.spans[ord(m.group()) - PUA_BASE], text)
    return _BRACKET_TOKEN_RE.sub(lambda m: masked.spans[int(m.group(1))], text)
