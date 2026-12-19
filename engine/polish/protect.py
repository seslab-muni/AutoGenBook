"""Spans of a section body that language passes must never change.

Everything a reader does not read as prose is protected: code (the citation
module's own `CODE_RE`, so both agree on what code is), math (pandoc's
`tex_math_dollars` and `tex_math_single_backslash` forms), citation markers
(`find_citations`, so a marker the engine cites is exactly a marker this
module protects), raw LaTeX environments, figures (`![caption](target)`, `[fig:<id>]`), links and
bare URLs, raw HTML (tags and comments), heading lines, table rows, indented
code and blocks whose layout depends on spacing (setext headings, simple tables,
rules).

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
from engine.figures.markers import PLACEMENT_RE
from engine.figures.markers import REFERENCE_RE as FIGURE_REFERENCE_RE

# `$$...$$` first, then `$...$` the way pandoc reads it: the opening `$` is not
# followed by a space, the closing one is not preceded by a space nor followed
# by a digit; `\(...\)` and `\[...\]` (tex_math_single_backslash).
_MATH_RES = (
    re.compile(r"\$\$.+?\$\$", re.DOTALL),
    re.compile(r"(?<![\\$])\$(?![\s$])(?:\\.|[^$\\\n])+?(?<![\s\\])\$(?!\d)"),
    re.compile(r"\\\([^\n]{1,500}?\\\)"),
    re.compile(r"\\\[[\s\S]{1,2000}?\\\]"),
    re.compile(r"\\begin\{(\w+\*?)\}[\s\S]{0,20000}?\\end\{\1\}"),  # raw LaTeX environment
)
_CODE_RES = (
    re.compile(r"(`+)[^`][\s\S]{0,2000}?(?<!`)\1(?!`)"),  # code span with any number of backticks
    re.compile(r"^(?: {4}|\t).*$", re.MULTILINE),  # indented code (and list continuations: kept as they are)
)
# A line that underlines or separates (setext heading, simple/multiline table,
# horizontal rule): spacing is layout in its block, so the whole block is kept.
# Horizontal whitespace as a reader sees it: Unicode spaces and invisible
# characters count, so a typography pass that turns them into plain spaces (or
# drops them) never changes which blocks are protected.
_HSPACE = r"(?:[^\S\n]|[\u200b\u2060\ufeff\u00ad])"
_LAYOUT_LINE_RE = re.compile(rf"^{_HSPACE}*(?:=+|-+(?:{_HSPACE}+-+)*){_HSPACE}*$", re.MULTILINE)
_BLOCK_SPLIT_RE = re.compile(rf"\n{_HSPACE}*\n")
# Figures: the figures module's own grammar (a caption may hold brackets, e.g. a
# citation), then any other image.
_FIGURE_RES = (
    PLACEMENT_RE,
    FIGURE_REFERENCE_RE,
    re.compile(r"!\[(?:[^\[\]\n]|\[[^\[\]\n]*\])*\]\([^)\n]*\)(?:\{[^}\n]*\})?"),
    re.compile(r"\[fig:[^\]\s]+\]"),  # a malformed reference (glued, odd id) is still not prose
)
_LINK_RES = (
    re.compile(r"\[[^\]\n]+\]\([^)\n]+\)"),  # inline link
    re.compile(r"<(?:https?|ftp|mailto):[^>\s]+>"),  # autolink
    re.compile(r"\b(?:https?|ftp)://[^\s<>()\[\]\"„“”…]*[^\s<>()\[\]\"„“”….,;:!?']"),  # bare URL
)
_HTML_RES = (
    re.compile(r"<!--[\s\S]{0,2000}?-->"),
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
    for rx in (*_CODE_RES, *_MATH_RES, *_FIGURE_RES, *_LINK_RES, *_HTML_RES, *_LINE_RES):
        raw += [(m.start(), m.end()) for m in rx.finditer(text) if m.end() > m.start()]
    raw += _layout_blocks(text)
    raw.sort()
    merged: list[Span] = []
    for start, end in raw:
        if merged and start < merged[-1].end:
            if end > merged[-1].end:
                merged[-1] = Span(merged[-1].start, end)
            continue
        merged.append(Span(start, end))
    return merged


def _layout_blocks(text: str) -> list[tuple[int, int]]:
    blocks: list[tuple[int, int]] = []
    start = 0
    for sep in [*_BLOCK_SPLIT_RE.finditer(text), None]:
        end = sep.start() if sep is not None else len(text)
        if _LAYOUT_LINE_RE.search(text, start, end):
            blocks.append((start, end))
        start = sep.end() if sep is not None else end
    return blocks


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
