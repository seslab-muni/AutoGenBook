"""Deterministic typography for model-written prose (always on, no LLM).

`normalize(text, language)` fixes what models get mechanically wrong and a
reader or a PDF font notices: invisible and non-breaking characters a model
emits instead of plain ones (U+2011, U+202F, zero-width spaces), straight
double quotes (Czech/Slovak/German `„…“`, English `“…”`), a spaced hyphen
used as a dash, numeric ranges with a hyphen, three dots, doubled spaces, and
in Czech/Slovak the vocalised prepositions (`k kořenům` -> `ke kořenům`).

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
_VOCALISING = frozenset({"cs", "sk"})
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


def _quote_rule(opening: str, closing: str, languages: frozenset[str], source: tuple[str, str] = ('"', '"')) -> Rule:
    left, right = (re.escape(c) for c in source)
    quote_chars = re.escape("".join(set(source)))
    pattern = re.compile(rf"(?<![\w{quote_chars}]){left}(?=\S)([^{quote_chars}\n]{{1,400}}?)(?<=\S){right}(?![\w{quote_chars}])")
    return Rule("quotes", pattern, lambda m: f"{opening}{m.group(1)}{closing}", languages)


# Order matters for idempotency: characters and spacing first, so the rules
# after them see the final spacing.
RULES: tuple[Rule, ...] = (
    Rule("char", _CHAR_RE, lambda m: _CHAR_MAP[m.group()]),
    Rule("spaces", re.compile(r"(?<=\S) {2,}(?=\S)"), " "),
    Rule("ellipsis", re.compile(r"(?<!\.)\.\.\.(?!\.)"), "…"),
    _quote_rule("„", "“", _LOW_HIGH_QUOTES),
    _quote_rule("„", "“", _LOW_HIGH_QUOTES, source=("“", "”")),  # an English pair in Czech text
    _quote_rule("“", "”", frozenset({"en"})),
    # A spaced hyphen between words is a dash (list markers start a line and never match).
    Rule("dash", re.compile(r"(?<=\S )-(?= \S)"), "–"),
    # 1939-1945, pp. 10-20: an ascending range of numbers of at most four digits
    # (ISO dates, identifiers like 9001-2015 and negative numbers do not match).
    Rule(
        "range",
        re.compile(r"(?<![\w/–-])(?<!\d[.,])(\d{1,4})-(\d{1,4})(?![\w/–-]|[.,]\d)"),
        lambda m: f"{m.group(1)}–{m.group(2)}" if int(m.group(1)) < int(m.group(2)) else m.group(),
    ),
    # k -> ke before k/g; s, z -> se, ze before s/z/š/ž; v -> ve before v/f.
    # Not after a digit and a space (`10 s` is seconds) or inside a word.
    Rule("vocalisation", re.compile(rf"(?<![\w.])(?<!\d )(?P<prep>[kKsSzZvV]) (?={_LETTER})"), lambda m: _vocalise(m), _VOCALISING),
)

_VOCALISED_BEFORE = {"k": "kg", "s": "szšž", "z": "szšž", "v": "vf"}


def _vocalise(m: re.Match[str]) -> str:
    prep = m.group("prep")
    following = m.string[m.end()]
    if following.lower() not in _VOCALISED_BEFORE[prep.lower()]:
        return m.group()
    shouting = prep.isupper() and m.string[m.end() : m.end() + 2].isupper()
    return f"{prep}{'E' if shouting else 'e'} "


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
