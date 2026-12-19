"""Deterministic typography for model-written prose (always on, no LLM).

`normalize(text, language)` fixes what models get mechanically wrong and a
reader or a PDF font notices: invisible and non-breaking characters a model
emits instead of plain ones (U+2011, U+202F, zero-width spaces), straight
double quotes (Czech/Slovak/German `„…“`, English `“…”`), a spaced hyphen
used as a dash, numeric ranges with a hyphen, three dots, doubled spaces, and
in Czech the vocalised prepositions (`k kořenům` -> `ke kořenům`).

Protected spans (`engine.polish.protect`: code, math, citations, figures,
links, HTML, headings, tables) are masked first and come back byte for byte.
Every rule is a pure regex substitution whose output never matches it again,
so `normalize` is idempotent. Non-breaking spaces after one-letter words are
*not* inserted here: the PDF gets them at typesetting time (`luavlna`), and
the Markdown stays free of invisible characters.

`findings(text, language)` counts what `normalize` would change, per rule
(the deterministic language metric of the benchmark).
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from dataclasses import dataclass
from typing import Callable

from engine.assemble.citations import CitationIndex
from engine.polish.protect import MaskError, mask, unmask

Replacement = str | Callable[[re.Match[str]], str]


@dataclass(frozen=True)
class Rule:
    name: str
    pattern: re.Pattern[str]
    replacement: Replacement
    languages: frozenset[str] | None = None  # None: every language

    def applies(self, language: str) -> bool:
        return self.languages is None or language in self.languages


_LOW_HIGH_QUOTES = frozenset({"cs", "sk", "de"})
_VOCALISING = frozenset({"cs"})  # Slovak vocalises differently (ku, so, zo, vo)
_LETTER = r"[^\W\d_]"

# Plain characters for the look-alikes models emit. U+00A0 is kept: it is the
# one non-breaking space an author may want, and LuaLaTeX handles it.
_CHAR_MAP = {
    "‐": "-",  # hyphen
    "‑": "-",  # non-breaking hyphen
    "‒": "–",  # figure dash
    " ": " ",  # narrow no-break space
    " ": " ",  # figure space
    " ": " ",  # thin space
    " ": " ",  # hair space
    "­": "",  # soft hyphen
    "​": "",  # zero-width space
    "⁠": "",  # word joiner
    "﻿": "",  # byte-order mark
}
_CHAR_RE = re.compile("[" + "".join(_CHAR_MAP) + "]")


_QUOTE_CHARS = '"“”„'


def _quote_rule(opening: str, closing: str, languages: frozenset[str], source: tuple[str, str] = ('"', '"')) -> Rule:
    """A pair of `source` quotes around a run without any other quote mark
    (so nested or unbalanced quotes are left alone and a second pass finds
    nothing), not escaped and not touching a word on the outside."""
    left, right = (re.escape(c) for c in source)
    quotes = re.escape(_QUOTE_CHARS)
    pattern = re.compile(
        rf"(?<![\w{quotes}\\]){left}(?=[^\s{quotes}])([^{quotes}\n]{{1,400}}?)(?<=[^\s\\{quotes}]){right}(?![\w{quotes}])"
    )
    return Rule("quotes", pattern, lambda m: f"{opening}{m.group(1)}{closing}", languages)


_MARKER_PREFIX_RE = re.compile(r"[^\S\n]*(?:>[^\S\n]*)*(?:(?:[-*+]|\d+[.)])[^\S\n]+)*")


def _dash(m: re.Match[str]) -> str:
    """`–`, unless everything before it on the line is list or quote markers
    (`1. - item`: a nested list marker)."""
    line_start = m.string.rfind("\n", 0, m.start()) + 1
    if _MARKER_PREFIX_RE.fullmatch(m.string, line_start, m.start()):
        return m.group()
    return "–"


def _range(m: re.Match[str]) -> str:
    """1939-1945, pp. 10-20, 98-102: ascending, no leading zero, and not so
    wide that it is more likely an identifier (555-1234)."""
    first, second = m.group(1), m.group(2)
    a, b = int(first), int(second)
    if first.startswith("0") or second.startswith("0") or not a < b <= a + max(a, 100):
        return m.group()
    return f"{first}–{second}"


# Order matters for idempotency: characters and spacing first, so the rules
# after them see the final spacing.
RULES: tuple[Rule, ...] = (
    Rule("char", _CHAR_RE, lambda m: _CHAR_MAP[m.group()]),
    Rule("spaces", re.compile(r"(?<=\S) {2,}(?=\S)"), " "),
    Rule("ellipsis", re.compile(r"(?<![.\\])\.\.\.(?!\.)"), "…"),
    _quote_rule("„", "“", _LOW_HIGH_QUOTES),
    _quote_rule("„", "“", _LOW_HIGH_QUOTES, source=("“", "”")),  # an English pair in Czech text
    _quote_rule("“", "”", frozenset({"en"})),
    # A spaced hyphen after a word, a number or closing punctuation is a dash;
    # list markers, quote markers and thematic breaks (`- - -`) never match.
    Rule("dash", re.compile(r"(?<=[\w)\]”“’'.,;:!?…%] )-(?= [^\s\-*+>])"), lambda m: _dash(m)),
    Rule("range", re.compile(r"(?<![\w/–\-@.])(?<!\d,)(\d{1,4})-(\d{1,4})(?![\w/–\-@]|[.,]\d)"), _range),
    # k -> ke before k/g; s, z -> se, ze before s/z/š/ž; v -> ve before v/f.
    # Not after a digit and a space (`10 s` is seconds) or inside a word.
    Rule("vocalisation", re.compile(rf"(?<![\w.])(?<!\d )(?P<prep>[kKsSzZvV]) (?={_LETTER})"), lambda m: _vocalise(m), _VOCALISING),
)

_VOCALISED_BEFORE = {"k": "kg", "s": "szšž", "z": "szšž", "v": "vf"}
# `x, y a z zůstávají`, `A, B a S`: a one-letter word before (optionally with a
# comma and a conjunction) makes the letter a variable, not a preposition.
_AFTER_LETTER_RE = re.compile(r"(?<!\w)[^\W\d_](?:, (?:(?:a|i|nebo|or|and) )?| (?:a|i|nebo|or|and) )$")
_NEXT_WORD_RE = re.compile(r"\w+")


def _vocalise(m: re.Match[str]) -> str:
    prep = m.group("prep")
    text = m.string
    following = _NEXT_WORD_RE.match(text, m.end())
    word = following.group() if following else ""
    if len(word) < 2 or word[0].lower() not in _VOCALISED_BEFORE[prep.lower()]:
        return m.group()
    if _AFTER_LETTER_RE.search(text, max(0, m.start() - 12), m.start()):
        return m.group()
    return f"{prep}e "


def _apply(text: str, language: str, counts: Counter[str] | None) -> str:
    text = unicodedata.normalize("NFC", text)
    for rule in RULES:
        if not rule.applies(language):
            continue
        replaced = 0

        def sub(m: re.Match[str], rule: Rule = rule) -> str:
            nonlocal replaced
            new = rule.replacement(m) if callable(rule.replacement) else rule.replacement
            if new != m.group():
                replaced += 1
            return new

        text = rule.pattern.sub(sub, text)
        if counts is not None and replaced:
            counts[rule.name] += replaced
    return text


def _language(language: str | None) -> str:
    return (language or "").split("-")[0].lower()


def normalize(text: str, language: str | None, index: CitationIndex | None = None) -> str:
    """`text` with the typography rules for `language` applied outside the
    protected spans. A text that cannot be masked is returned unchanged."""
    try:
        masked = mask(text, index)
    except MaskError:
        return text
    return unmask(masked, _apply(masked.text, _language(language), None))


def findings(text: str, language: str | None, index: CitationIndex | None = None) -> Counter[str]:
    """How many changes each rule would make (empty for a clean text)."""
    counts: Counter[str] = Counter()
    try:
        masked = mask(text, index)
    except MaskError:
        return counts
    _apply(masked.text, _language(language), counts)
    return counts
