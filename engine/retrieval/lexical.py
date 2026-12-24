"""Lexical retrieval: bm25s over lemmatised, accent-insensitive tokens.

Czech inflection ("učitel", "učitele", "učitelům") collapses to one lemma
with simplemma (dictionary-based, no models) before accents are folded, so a
Czech query matches every form of the word. The old tokeniser (accent fold +
`[a-z0-9]+`, no lemmatisation) is kept as `mode="plain"` for the benchmark.

Two guards keep the words a Czech query shares with an English source (the
project's main case) from being lost in lemmatisation:
- all-caps acronyms (AI, DPIA, EDSAC) are not lemmatised: the dictionaries
  turn some of them into other words (English `ai` -> `be`, a stopword);
- a non-English text keeps each word's folded surface form next to its lemma,
  so loanwords still match (`data` next to the Czech lemma `datum`).
"""

from __future__ import annotations

import re
import unicodedata
from functools import lru_cache
from typing import Iterator, Sequence

import numpy as np

# Bump when `word_forms` changes what it yields: stored tokens (the sources' BM25 cache, the
# book's passages) are rebuilt. 2: a compound with a one-letter part keeps its letter.
TOKENS_VERSION = 2
# A word, or a hyphenated run of words (split again in `_words`); U+2010/U+2011 are hyphens too.
_WORD_RE = re.compile(r"\w+(?:[-‐‑]\w+)*", re.UNICODE)
_HYPHEN_RE = re.compile(r"[-‐‑]")
_PLAIN_RE = re.compile(r"[a-z0-9]+")
STOPWORDS = {
    "en": set(
        "a an the and or but if of to in on at by for with from as is are was were be been being this that these those "
        "it its into than then there their they them he she we you i not no do does did so such can could may might will "
        "would should which who whom whose what when where why how all any each more most other some own same very".split()
    ),
    "cs": set(
        "a i o u v ve z ze s se na do od po pro při za je jsou byl byla bylo byli být jak že to ten ta tu ty tím této "
        "tohoto který která které kteří jako ale nebo ani aby by jen již už tak také i k ke co kdo kde kdy proč jejich "
        "jeho její jsem jsi jsme jste nás vás mu mi ho jí".split()
    ),
}


def fold(text: str) -> str:
    normalized = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in normalized if not unicodedata.combining(ch)).casefold()


def plain_tokens(text: str) -> list[str]:
    """The old engine's tokeniser (`rag_kb._tokenize`)."""
    return _PLAIN_RE.findall(fold(text))


@lru_cache(maxsize=200_000)
def _lemma(word: str, lang: str) -> str:
    try:
        import simplemma

        langs = (lang, "en") if lang != "en" else ("en",)
        return simplemma.lemmatize(word, lang=langs)
    except Exception:  # noqa: BLE001 - unknown language code etc.
        return word


def _letter(part: str) -> bool:
    return len(part) == 1 and not part.isdigit()


def _words(text: str) -> Iterator[list[str]]:
    """The words of `text`, each as its parts: one part, or the parts of a
    hyphenated compound with a one-letter part ("T-shaped", "X-ray", "S-D"),
    the letter joined to the part after it (before it, at the end). A letter
    between two longer parts ("one-to-a-customer", "Česko-a-Slovensko") is a
    word of its own, as is a clitic after an apostrophe ("arm's-length")."""
    for match in _WORD_RE.finditer(text):
        groups: list[list[str]] = []
        pending: list[str] = []  # letters waiting for the part they belong to
        parts = _HYPHEN_RE.split(match.group(0))
        at = match.start()
        if at >= 2 and text[at - 1] in "'’" and text[at - 2].isalnum() and _letter(parts[0]):
            groups.append([parts.pop(0)])
        for index, part in enumerate(parts):
            if _letter(part):
                between = 0 < index < len(parts) - 1 and not _letter(parts[index - 1]) and not _letter(parts[index + 1])
                if between:
                    groups.append([part])
                else:
                    pending.append(part)
                continue
            groups.append([*pending, part])
            pending = []
        if pending:
            if groups:
                groups[-1].extend(pending)
            else:
                groups.append(pending)
        yield from groups


def _token(part: str, lang: str) -> tuple[str, bool]:
    """A part's folded lemma (a letter's or an acronym's folded self), and
    whether it is an acronym."""
    acronym = part.isupper() and len(part) <= 8
    keep = acronym or _letter(part)
    return fold(part.casefold() if keep else _lemma(part.casefold(), lang).casefold()), acronym


def word_forms(text: str, lang: str = "en") -> list[tuple[str, ...]]:
    """The index tokens of each word of `text` (stopwords and single letters
    dropped): its folded lemma and, in a non-English text, its folded surface
    form when that differs. A compound with a one-letter part is one word: its
    letters joined to the lemma of the rest ("T-shaped" -> `tshape`), so it
    matches "T-shape", not a text that only says "shape"."""
    stop = STOPWORDS.get(lang, set()) | STOPWORDS["en"]
    out: list[tuple[str, ...]] = []
    for parts in _words(text):
        word = "".join(parts).casefold()
        if len(parts) == 1 and (word in stop or _letter(word)):
            continue
        tokens = [_token(part, lang) for part in parts]
        token = "".join(t for t, _acronym in tokens)
        acronym = all(a for _t, a in tokens)
        surface = fold(word)
        forms: list[str] = []
        if token and token not in stop:
            forms.append(token)
        if lang != "en" and not acronym and surface != token and surface not in stop:
            forms.append(surface)
        if forms:
            out.append(tuple(forms))
    return out


def lemma_tokens(text: str, lang: str = "en") -> list[str]:
    return [token for forms in word_forms(text, lang) for token in forms]


def detect_lang(text: str, default: str = "en") -> str:
    from engine.spec.language import detect_language

    return detect_language(text[:5000], default=default)


class LexicalIndex:
    """BM25 over a fixed corpus; `mode` is `lemma` (default) or `plain`."""

    def __init__(self, texts: Sequence[str], langs: Sequence[str], *, mode: str = "lemma") -> None:
        self.mode = mode
        self._index([self.tokenize(text, lang) for text, lang in zip(texts, langs)])

    @classmethod
    def from_tokens(cls, corpus: Sequence[Sequence[str]], *, mode: str = "lemma") -> "LexicalIndex":
        """An index over documents tokenised already (by `tokenize` in the same
        `mode`), e.g. tokens stored next to the text they came from."""
        index = cls.__new__(cls)
        index.mode = mode
        index._index([list(tokens) for tokens in corpus])
        return index

    def _index(self, corpus: list[list[str]]) -> None:
        import bm25s

        self.size = len(corpus)
        self._bm25 = bm25s.BM25(k1=1.5, b=0.75)
        if self.size:
            self._bm25.index(corpus, show_progress=False)

    def tokenize(self, text: str, lang: str = "en") -> list[str]:
        return plain_tokens(text) if self.mode == "plain" else lemma_tokens(text, lang)

    def scores(self, query: str, lang: str = "en") -> np.ndarray:
        if not self.size:
            return np.zeros(0, dtype=np.float32)
        tokens = self.tokenize(query, lang)
        if not tokens:
            return np.zeros(self.size, dtype=np.float32)
        return np.asarray(self._bm25.get_scores(tokens), dtype=np.float32)

    def search(self, query: str, *, lang: str = "en", top: int = 30, mask: np.ndarray | None = None) -> list[tuple[int, float]]:
        scores = self.scores(query, lang)
        if scores.size == 0:
            return []
        if mask is not None:
            scores = np.where(mask, scores, -np.inf)
        order = np.argsort(-scores, kind="stable")[:top]
        return [(int(i), float(scores[i])) for i in order if np.isfinite(scores[i]) and scores[i] > 0]
