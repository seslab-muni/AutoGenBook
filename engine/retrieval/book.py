"""Search in a book's own text (issue #292): an author paraphrases what they
are looking for and gets the passages of their book that say it.

The corpus is the book's sections, split into *passages* (`split_passages`):
a paragraph, a list, a table, a code block or a figure, each with its
character range in the section's Markdown so a hit can be opened at its place.
Short paragraphs and lists join the next one (a list or a table keeps the
sentence that introduces it; a table, a code block or a figure is otherwise
a passage of its own), and a paragraph, list or table over the token budget
is cut between sentences, items or rows. What is indexed is the passage's plain text (`Passage.text`: markup, citation markers
and image targets removed) behind its heading path - the book's section titles
and the body headings above the passage.

`BookSearch` ranks passages with the retrieval the engine uses for sources:
lemmatised BM25 (every inflected form of a Czech word matches) and dense
embeddings, fused by reciprocal rank fusion, optionally reranked. Embeddings
are optional per passage, so a partly embedded book is searched over what is
embedded plus the word index; when the query cannot be embedded the word index
answers alone. Each hit says which signal found it: `exact` (every query word
occurs in the passage's text, in some form) and/or `meaning` (embeddings ranked it
among the candidates, above `min_similarity`). When the embeddings ran and
neither found anything, the closest passages are listed as `weak` matches.

Defaults are the measured ones (`scripts/bench_book_search.py`, issue #292):
once the embeddings ran, the word side contributes only passages holding every
query word (`LEXICAL_EXACT_ONLY`), meaning hits need cosine `MIN_SIMILARITY`,
queries are embedded with `BOOK_SEARCH_INSTRUCTION`, all dimensions are kept
(cutting them cost recall) and no reranker is used (0.6-1.25 s slower and
worse recall at 5 on both books).
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from typing import Iterable, Sequence

import numpy as np

from engine.assemble.citations import KEY_PREFIXES
from engine.retrieval.chunking import count_tokens, sentence_spans
from engine.retrieval.context import best_window
from engine.retrieval.dense import EmbeddingBackend, normalize_rows
from engine.retrieval.fusion import rrf
from engine.retrieval.lexical import TOKENS_VERSION, LexicalIndex, lemma_tokens, word_forms
from engine.retrieval.rerank import Reranker

# Bump when splitting or `Passage.text` changes: stored passages are rebuilt and, their digests
# changing, embedded again. A tokeniser change (`lexical.TOKENS_VERSION`) rebuilds the words only.
PASSAGE_VERSION = 2  # 2: a sentence keeps the quotes and brackets that close it (#409)
PASSAGE_TOKENS = 220  # a paragraph longer than this is cut at sentence boundaries
MIN_PASSAGE_TOKENS = 25  # a shorter block joins the next one
SEARCH_CANDIDATES = 30
# qwen3-embedding-4b with BOOK_SEARCH_INSTRUCTION: questions a book does not answer topped out at
# cosine 0.36 (Czech) / 0.28 (English); 0.35 left one of 20 with results and cost one English
# answer at rank 5 (scripts/bench_book_search.py, issue #292). Model-specific.
MIN_SIMILARITY = 0.35
BOOK_SEARCH_INSTRUCTION = "Given what an author is looking for in their own book, retrieve the passages of the book that say it"
LEXICAL_WEIGHT = 1.0
# The word side contributes only passages holding every query word (in some form): fusing
# partial word matches with the embeddings lost paraphrases (English recall@5 0.72 vs 0.84).
LEXICAL_EXACT_ONLY = True
# When nothing is found, the closest passages are listed as weak matches: at most WEAK_HITS,
# none more than WEAK_MARGIN under the closest. No cosine bound: questions the books do not
# answer at all (sourdough, offside) reached 0.342 in Czech, above the owner's English case
# (0.328), so a bound hides that case or keeps the off-topic ones (scripts/bench_book_search.py).
WEAK_HITS = 3
WEAK_MARGIN = 0.05
SNIPPET_CHARS = 300

_HEADING_RE = re.compile(r"^ {0,3}(#{1,6})\s+(.*?)\s*#*\s*$")
# A backtick fence's info string holds no backtick (CommonMark): "```js```" is inline code.
_FENCE_RE = re.compile(r"^ {0,3}(?:(?P<ticks>`{3,})(?!.*`)|(?P<tildes>~{3,}))")
_MATH_OPEN = {"$$": "$$", "\\[": "\\]"}  # a display-math line of its own -> its closer
_LIST_RE = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+")
_TABLE_RE = re.compile(r"^\s*\|")
_TABLE_RULE_RE = re.compile(r"^\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*$")
_IMAGE_LINE_RE = re.compile(r"^\s*!\[(?P<alt>[^\]]*)\]\([^)]*\)\s*(?:\{[^}]*\})?\s*$")
_IMAGE_RE = re.compile(r"!\[(?P<alt>[^\]]*)\]\([^)]*\)(?:\{[^}]*\})?")
_LINK_RE = re.compile(r"(?<!!)\[(?P<text>[^\]]+)\]\([^)]*\)")
# Citation markers as the engine writes them (`[kb_...]`, `[web_...; ...]`), figure
# references (`[fig:...]`) and numbered references of an exported book (`[3]`, `[3, 7]`).
_MARKER_RE = re.compile(r"\s?\[(?P<body>[A-Za-z0-9_.:\-]+(?:\s*[,;]\s*[A-Za-z0-9_.:\-]+)*)\](?![(\[])")
_MARKER_PREFIXES = (*KEY_PREFIXES, "fig:")  # citation keys and figure references
_EMPTY_PARENS_RE = re.compile(r"\s?\(\s*\)")
_EMPHASIS_RE = re.compile(r"(\*\*|__|(?<!\w)[*_](?=\S)|(?<=\S)[*_](?!\w))")
_SPACES_RE = re.compile(r"[ \t]+")
_STANDALONE = {"code", "figure", "table"}  # never joined with what follows


@dataclass(frozen=True)
class Passage:
    """One searchable piece of a section. `start`/`end` are offsets (code points)
    into the section's Markdown; `text` is what is indexed and shown."""

    section: str
    start: int
    end: int
    text: str
    heading: tuple[str, ...] = ()
    kind: str = "paragraph"  # paragraph | list | table | code | figure

    @property
    def index_text(self) -> str:
        path = " › ".join(h for h in self.heading if h)
        return f"{path}\n{self.text}" if path else self.text

    @property
    def digest(self) -> str:
        """Identifies the indexed input: a passage whose digest is unchanged needs
        no new embedding, wherever in the book it moved."""
        return hashlib.sha256(f"{PASSAGE_VERSION}\x1f{self.index_text}".encode("utf-8")).hexdigest()


def _is_marker(body: str) -> bool:
    tokens = [t.strip() for t in re.split(r"[,;]", body) if t.strip()]
    return bool(tokens) and all(t.startswith(_MARKER_PREFIXES) or t.isdigit() for t in tokens)


def plain_text(markdown: str) -> str:
    """The words of a Markdown block: emphasis, link and image targets, table
    rules and pipes, list bullets and citation markers removed."""
    text = _MARKER_RE.sub(lambda m: "" if _is_marker(m.group("body")) else m.group(0), markdown.replace("\r", ""))
    text = _EMPTY_PARENS_RE.sub("", text)  # `([fig:...])` once its marker is gone
    text = _IMAGE_RE.sub(lambda m: m.group("alt"), text)
    text = _LINK_RE.sub(lambda m: m.group("text"), text)
    lines: list[str] = []
    for line in text.split("\n"):
        if _TABLE_RULE_RE.match(line) and "-" in line:
            continue
        if _FENCE_RE.match(line):
            continue
        line = _LIST_RE.sub("", line)
        if _TABLE_RE.match(line):
            line = " ".join(cell.strip() for cell in line.strip().strip("|").split("|"))
        lines.append(line)
    text = "\n".join(lines).replace("`", "")
    text = _EMPHASIS_RE.sub("", text)
    text = _SPACES_RE.sub(" ", text)
    return re.sub(r"\n\s*", "\n", text).strip()


@dataclass
class _Block:
    start: int
    end: int
    kind: str
    heading: tuple[str, ...]
    under: int  # how many heading lines precede it: blocks under different headings never join


def _closes(line: str, fence: str) -> bool:
    """CommonMark: a fence closes on a line of at least as many of the same
    character and nothing else."""
    stripped = line.strip()
    return len(stripped) >= len(fence) and set(stripped) == {fence[0]} and len(line) - len(line.lstrip(" ")) <= 3


def _blocks(markdown: str, titles: tuple[str, ...]) -> list[_Block]:
    """Blank-line separated blocks with their kind; a fenced code block is one
    block whatever it contains; heading lines become the heading path, not
    blocks. Display math opened on a line of its own (`$$`, `\\[`) runs to the
    line holding its closer (`$$ (1)` too) and never across a blank line, as
    in pandoc (`engine/assemble/markdown.py`), so a `#` inside is no heading
    and an unclosed `$$` cannot swallow the section. Offsets exclude a CRLF's `\r`."""
    blocks: list[_Block] = []
    inner: list[tuple[int, str]] = []  # (level, text) of body headings
    headings = 0
    offset = 0
    current: tuple[int, int, str] | None = None  # (start, end, kind)
    fence: str | None = None
    math: str | None = None  # the closer of an open display-math block

    def close() -> None:
        nonlocal current
        if current is not None:
            heading = titles + tuple(text for _level, text in inner)
            blocks.append(_Block(current[0], current[1], current[2], heading, headings))
            current = None

    for raw in markdown.split("\n"):
        line = raw.removesuffix("\r")
        start, end = offset, offset + len(line)
        offset += len(raw) + 1
        if fence is not None:
            assert current is not None
            current = (current[0], end, current[2])
            if _closes(line, fence):
                fence = None
                close()
            continue
        if math is not None:
            if line.strip():
                assert current is not None
                current = (current[0], end, current[2])
                if math in line:
                    math = None
                continue
            math = None  # a blank line ends display math; the block ends below
        fence_match = _FENCE_RE.match(line)
        if fence_match:
            close()
            fence = fence_match.group("ticks") or fence_match.group("tildes")
            current = (start, end, "code")
            continue
        if line.strip() in _MATH_OPEN:
            # Display math belongs to the paragraph it stands in.
            math = _MATH_OPEN[line.strip()]
            current = (current[0], end, current[2]) if current is not None else (start, end, "paragraph")
            continue
        if not line.strip():
            close()
            continue
        heading_match = _HEADING_RE.match(line)
        if heading_match:
            close()
            headings += 1
            level = len(heading_match.group(1))
            while inner and inner[-1][0] >= level:
                inner.pop()
            inner.append((level, plain_text(heading_match.group(2))))
            continue
        if current is None:
            if _IMAGE_LINE_RE.match(line):
                kind = "figure"
            elif _TABLE_RE.match(line):
                kind = "table"
            elif _LIST_RE.match(line):
                kind = "list"
            else:
                kind = "paragraph"
            current = (start, end, kind)
        else:
            current = (current[0], end, current[2])
    close()
    return blocks


def _units(markdown: str, start: int, end: int, kind: str) -> list[tuple[int, int]]:
    """Where an over-budget block may be cut (offsets into `markdown`): between
    sentences of a paragraph, between the items of a list (at the first item's
    indent), between the rows of a table. What precedes the first item or row
    (the sentence introducing it) is a unit of its own."""
    text = markdown[start:end]
    if kind == "paragraph":
        return [(start + a, start + b) for a, b in sentence_spans(text)]
    cuts = [0]
    indent: int | None = None
    position = 0
    for line in text.split("\n"):
        if position:
            if kind == "table" and _TABLE_RE.match(line) and not _TABLE_RULE_RE.match(line):
                cuts.append(position)
            elif kind == "list" and _LIST_RE.match(line):
                depth = len(line) - len(line.lstrip())
                if indent is None:
                    indent = depth
                if depth <= indent:
                    cuts.append(position)
        elif kind == "list" and _LIST_RE.match(line):
            indent = len(line) - len(line.lstrip())
        position += len(line) + 1
    spans = []
    for a, b in zip(cuts, [*cuts[1:], len(text)]):
        piece = text[a:b]
        if piece.strip():
            lead = len(piece) - len(piece.lstrip())
            spans.append((start + a + lead, start + a + lead + len(piece.strip())))
    return spans


def split_passages(
    section: str,
    markdown: str,
    titles: Sequence[str] = (),
    *,
    budget: int = PASSAGE_TOKENS,
    min_tokens: int = MIN_PASSAGE_TOKENS,
) -> list[Passage]:
    """The passages of one section. `titles` is the section's heading path (the
    chapter and section titles), prefixed to every passage's index text."""
    titles = tuple(t.strip() for t in titles if t and t.strip())
    blocks = [b for b in _blocks(markdown, titles) if plain_text(markdown[b.start : b.end])]
    passages: list[Passage] = []

    def emit(start: int, end: int, kind: str, heading: tuple[str, ...]) -> None:
        raw = markdown[start:end]
        start, end = start + len(raw) - len(raw.lstrip()), end - (len(raw) - len(raw.rstrip()))
        text = plain_text(markdown[start:end])
        if text:
            passages.append(Passage(section, start, end, text, heading, kind))

    def tokens_of(start: int, end: int) -> int:
        return count_tokens(plain_text(markdown[start:end]))

    def cut(start: int, end: int, kind: str, heading: tuple[str, ...], units: str | None = None) -> None:
        """Consecutive units up to the budget; a list item over it is cut at its sentences."""
        group: tuple[int, int] | None = None
        group_tokens = 0
        for a, b in _units(markdown, start, end, units or kind):
            n = tokens_of(a, b)
            if n > budget and units is None and kind == "list":
                if group is not None:
                    emit(*group, kind, heading)
                    group, group_tokens = None, 0
                cut(a, b, kind, heading, units="paragraph")
                continue
            if group is not None and group_tokens + n > budget:
                emit(*group, kind, heading)
                group, group_tokens = None, 0
            group = (group[0] if group is not None else a, b)
            group_tokens += n
        if group is not None:
            emit(*group, kind, heading)

    index = 0
    while index < len(blocks):
        block = blocks[index]
        start, end, kind = block.start, block.end, block.kind
        tokens = tokens_of(start, end)
        # Join the following blocks while this one is short or introduces a list/table.
        while index + 1 < len(blocks):
            following = blocks[index + 1]
            if following.under != block.under or kind in _STANDALONE or following.kind in {"code", "figure"}:
                break
            # A paragraph that fits the budget and ends with ":" keeps the list or table it
            # introduces, however long that is (it is cut between items or rows below).
            introduces = (
                kind == "paragraph"
                and tokens <= budget
                and markdown[start:end].rstrip().endswith(":")
                and following.kind in {"list", "table"}
            )
            if following.kind == "table" and not introduces:
                break
            following_tokens = tokens_of(following.start, following.end)
            if not (tokens < min_tokens or introduces) or (tokens + following_tokens > budget and not introduces):
                break
            index += 1
            end = following.end
            tokens += following_tokens
            if kind == "paragraph" and following.kind != "paragraph":
                kind = following.kind
        index += 1
        if tokens <= budget or kind in {"code", "figure"}:
            emit(start, end, kind, block.heading)
        else:
            cut(start, end, kind, block.heading)
    return passages


def truncate_dims(matrix: np.ndarray, dims: int | None) -> np.ndarray:
    """The first `dims` components, renormalised (Matryoshka-trained models such
    as Qwen3-Embedding keep their ranking when cut); unchanged when None."""
    matrix = np.asarray(matrix, dtype=np.float32)
    if dims is None or matrix.ndim != 2 or dims >= matrix.shape[1]:
        return matrix
    return normalize_rows(matrix[:, :dims])


def snippet(passage: Passage, query: str, lang: str = "en", chars: int = SNIPPET_CHARS) -> str:
    """The passage's text, or its run of sentences that shares most words with
    `query` when it is longer than `chars`."""
    text = re.sub(r"\s+", " ", passage.text).strip()
    return best_window(text, query, chars, lang)


@dataclass(frozen=True)
class BookHit:
    passage: int  # index into `BookSearch.passages`
    score: float
    exact: bool
    meaning: bool
    weak: bool = False  # one of the closest passages, listed because nothing else was found


@dataclass
class BookSearchResult:
    hits: list[BookHit]
    dense_used: bool  # False: the query was not embedded (no backend, nothing embedded, or the request failed)
    dense_error: str | None = None
    timings: dict[str, float] = field(default_factory=dict)


class BookSearch:
    """Hybrid search over a book's passages.

    `vectors` holds one row per passage (normalised), `None` for the whole
    book or a row of zeros for a passage not embedded yet; `tokens`, when
    given, are the passages' `lemma_tokens(index_text, lang)` (stored ones),
    saving the tokenisation."""

    def __init__(
        self,
        passages: Sequence[Passage],
        *,
        lang: str = "en",
        vectors: np.ndarray | None = None,
        tokens: Sequence[Sequence[str]] | None = None,
        embedder: EmbeddingBackend | None = None,
        reranker: Reranker | None = None,
        dims: int | None = None,
        candidates: int = SEARCH_CANDIDATES,
        min_similarity: float = MIN_SIMILARITY,
        lexical_weight: float = LEXICAL_WEIGHT,
        lexical_exact_only: bool = LEXICAL_EXACT_ONLY,
        weak_hits: int = WEAK_HITS,
        weak_margin: float = WEAK_MARGIN,
    ) -> None:
        self.passages = list(passages)
        self.lang = lang
        corpus = [list(t) for t in tokens] if tokens is not None else [passage_tokens(p, lang) for p in self.passages]
        if len(corpus) != len(self.passages):
            raise ValueError("tokens must have one entry per passage")
        self.lexical = LexicalIndex.from_tokens(corpus) if corpus else None
        self.matrix: np.ndarray | None = None
        self.embedded = np.zeros(len(self.passages), dtype=bool)
        if vectors is not None and len(self.passages):
            matrix = truncate_dims(np.asarray(vectors, dtype=np.float32), dims)
            if matrix.shape[0] != len(self.passages):
                raise ValueError("vectors must have one row per passage")
            self.embedded = np.linalg.norm(matrix, axis=1) > 0
            self.matrix = matrix
        self.embedder = embedder
        self.reranker = reranker
        self.dims = dims
        self.candidates = candidates
        self.min_similarity = min_similarity
        self.lexical_weight = lexical_weight
        self.lexical_exact_only = lexical_exact_only
        self.weak_hits = weak_hits
        self.weak_margin = weak_margin

    def query_tokens(self, query: str) -> list[str]:
        return lemma_tokens(query, self.lang)

    def lexical_ranking(self, query: str) -> list[int]:
        if self.lexical is None:
            return []
        tokens = self.query_tokens(query)
        if not tokens:
            return []
        scores = np.asarray(self.lexical._bm25.get_scores(tokens), dtype=np.float32)
        order = np.argsort(-scores, kind="stable")[: self.candidates]
        return [int(i) for i in order if scores[i] > 0]

    async def similarities(self, query: str, embedder: EmbeddingBackend | None = None) -> np.ndarray | None:
        """The query's cosine with every passage (-inf: not embedded), None when
        nothing can be compared. Raises what the embedding request raises.
        `embedder` overrides the search's own (one shared index, a key per caller)."""
        embedder = embedder or self.embedder
        if self.matrix is None or embedder is None or not self.embedded.any():
            return None
        vector = truncate_dims(await embedder.embed([query], kind="query"), self.dims)[0]
        return np.where(self.embedded, self.matrix @ vector, -np.inf)

    def dense_ranking(self, similarities: np.ndarray) -> list[int]:
        """The candidates at or above the similarity floor, best first."""
        order = np.argsort(-similarities, kind="stable")[: self.candidates]
        return [int(i) for i in order if np.isfinite(similarities[i]) and similarities[i] >= self.min_similarity]

    def closest(self, similarities: np.ndarray) -> list[int]:
        """The weak matches: the `weak_hits` closest passages, best first, none
        more than `weak_margin` under the best, none at a cosine of 0 or below
        (nothing in common)."""
        order = np.argsort(-similarities, kind="stable")[: self.weak_hits]
        if not len(order) or not similarities[order[0]] > 0:
            return []
        bound = float(similarities[order[0]]) - self.weak_margin
        return [int(i) for i in order if similarities[i] > 0 and similarities[i] >= bound]

    def is_exact(self, query: str, index: int) -> bool:
        """Every word of `query` occurs in the passage's own text, in any form
        (its lemma or its surface form matches; the headings do not count)."""
        words = word_forms(query, self.lang)
        present = set(lemma_tokens(self.passages[index].text, self.lang))
        return bool(words) and all(present.intersection(forms) for forms in words)

    async def search(
        self,
        query: str,
        *,
        limit: int = 20,
        lexical: bool = True,
        dense: bool = True,
        rerank: bool = True,
        embedder: EmbeddingBackend | None = None,
    ) -> BookSearchResult:
        import time

        query = query.strip()
        timings: dict[str, float] = {}
        if not query or not self.passages or limit <= 0:
            return BookSearchResult([], dense_used=False, timings=timings)
        t0 = time.perf_counter()
        lexical_ids = self.lexical_ranking(query) if lexical else []
        exact = {i for i in lexical_ids if self.is_exact(query, i)}
        timings["lexical_s"] = time.perf_counter() - t0
        dense_ids: list[int] = []
        similarities: np.ndarray | None = None
        dense_error: str | None = None
        if dense:
            t0 = time.perf_counter()
            try:
                similarities = await self.similarities(query, embedder)
            except Exception as exc:  # noqa: BLE001 - the word index still answers
                dense_error = f"{type(exc).__name__}: {exc}"[:300]
            if similarities is not None:
                dense_ids = self.dense_ranking(similarities)
            if similarities is not None or dense_error is not None:
                timings["dense_s"] = time.perf_counter() - t0
        dense_used = similarities is not None
        if self.lexical_exact_only and dense_used:
            # Passages that share only some of the words are what the embeddings rank better -
            # once they ran: without them (no vectors, a failed request) partial matches are all
            # there is, and a passage not embedded yet keeps its word match too.
            lexical_ids = [i for i in lexical_ids if i in exact or not self.embedded[i]]
        if lexical_ids and dense_ids:
            fused = [i for i, _s in rrf([lexical_ids, dense_ids], weights=[self.lexical_weight, 1.0])]
        else:
            fused = lexical_ids or dense_ids
        if not fused:
            # Nothing holds every word and nothing reaches the floor: the closest passages, flagged
            # weak, tell "the book does not say this" from "search found nothing". Without the
            # embeddings the partial word matches above answer instead.
            weak = self.closest(similarities) if similarities is not None else []
            hits = [BookHit(passage=i, score=1.0 / (60 + rank), exact=False, meaning=False, weak=True)
                    for rank, i in enumerate(weak[:limit], start=1)]
            return BookSearchResult(hits, dense_used=dense_used, dense_error=dense_error, timings=timings)
        fused = fused[: self.candidates]
        scores = [1.0 / (60 + rank) for rank in range(1, len(fused) + 1)]
        if rerank and self.reranker is not None and len(fused) > 1:
            t0 = time.perf_counter()
            try:
                reranked = await self.reranker.rerank(query, [self.passages[i].index_text[:2000] for i in fused])
                order = sorted(range(len(fused)), key=lambda j: -reranked[j])
                fused = [fused[j] for j in order]
                scores = [float(reranked[j]) for j in order]
            except Exception:  # noqa: BLE001 - the fused order stands
                pass
            timings["rerank_s"] = time.perf_counter() - t0
        meaning = set(dense_ids)
        hits = [
            BookHit(passage=i, score=s, exact=i in exact or self.is_exact(query, i), meaning=i in meaning)
            for i, s in zip(fused[:limit], scores[:limit])
        ]
        return BookSearchResult(hits, dense_used=dense_used, dense_error=dense_error, timings=timings)


def section_digest(markdown: str, titles: Sequence[str], lang: str) -> str:
    """Identifies what a section's passages and their word tokens are built
    from (its Markdown, heading path and language, the splitter's and the
    tokeniser's versions):
    a section whose digest is unchanged needs no new split."""
    parts = [f"{PASSAGE_VERSION}.{TOKENS_VERSION}", lang, *(t.strip() for t in titles if t and t.strip())]
    return hashlib.sha256(("\x1f".join(parts) + "\x1e" + markdown).encode("utf-8")).hexdigest()


def vector_bytes(vector: np.ndarray) -> bytes:
    """A normalised vector as stored: float16, little-endian (all dimensions;
    float16 changed no rank in the benchmark)."""
    return np.asarray(vector, dtype="<f2").tobytes()


def vectors_from_bytes(blobs: Sequence[bytes | None], dims: int) -> np.ndarray:
    """One float32 row per blob, a row of zeros (not embedded) for None or a
    blob of another size."""
    matrix = np.zeros((len(blobs), dims), dtype=np.float32)
    for row, blob in enumerate(blobs):
        if blob is not None and len(blob) == dims * 2:
            matrix[row] = np.frombuffer(blob, dtype="<f2")
    return matrix


def passage_tokens(passage: Passage, lang: str) -> list[str]:
    """What the word index stores for a passage."""
    return lemma_tokens(passage.index_text, lang)


def book_passages(sections: Iterable[tuple[str, Sequence[str], str]]) -> list[Passage]:
    """Every passage of a book given as `(section key, heading path, Markdown)`
    in reading order."""
    out: list[Passage] = []
    for key, titles, markdown in sections:
        out.extend(split_passages(key, markdown, titles))
    return out
