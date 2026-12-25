"""Does the cited excerpt support the sentence (issue #354)?

A citation key names one retrieved excerpt (`kb_<source>_page_3_1`) or a
page of a source (`ids.source_marker`), so the question has the two texts it
needs: the sentence the marker is attached to and the excerpt it names.

- `cited_sentences(body, index)`: every sentence of a section that carries a
  citation, with the keys attached to it and its neighbours in the paragraph.
  A marker belongs to the sentence it stands in; one that opens a sentence
  (written after the previous full stop) belongs to the sentence before it.
- `Excerpts`: the text a key names - the excerpt the writer was shown under
  that key (the retrieved context of the section), else the knowledge-base
  chunk itself with its neighbours, as retrieval expands it, or the text of
  the page a source-level marker names. None for a key that names a whole
  source or nothing the knowledge base has: it cannot be checked.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from engine.agents.base import Agent
from engine.agents.models import CitationSupport, SupportVerdict
from engine.assemble.citations import CitationIndex, find_citations, merge_adjacent
from engine.retrieval.chunking import sentence_spans
from engine.retrieval.context import excerpts_by_key, expand_excerpt
from engine.retrieval.ids import parse_kb_key

if TYPE_CHECKING:
    from engine.llm.client import LLMClient
    from engine.retrieval.kb import KnowledgeBase

_PARAGRAPH_RE = re.compile(r"\n[ \t]*\n")
# Blocks that are not prose: headings, figures, tables, display math, lists of code.
_NOT_PROSE_RE = re.compile(r"^\s*(#{1,6}\s|!\[|\||\$\$|```|~~~|<)")
EXCERPT_CHARS = 1500


@dataclass(frozen=True)
class CitedSentence:
    """A sentence of a section that carries at least one citation: `start`,
    `end` its span in the section body (the markers inside it included), `text` the
    sentence without its markers, `keys` the canonical keys attached to it in
    order, `previous`/`following` the sentences around it in its paragraph
    (without markers, "" at a paragraph's edge)."""

    start: int
    end: int
    text: str
    keys: tuple[str, ...]
    previous: str = ""
    following: str = ""


def _plain(text: str) -> str:
    """A sentence with its markers blanked: whitespace collapsed, no space before punctuation."""
    return re.sub(r"\s+([.,;:!?…)])", r"\1", re.sub(r"\s+", " ", text).strip())


def _paragraphs(body: str) -> list[tuple[int, int]]:
    spans, pos = [], 0
    for match in _PARAGRAPH_RE.finditer(body):
        spans.append((pos, match.start()))
        pos = match.end()
    spans.append((pos, len(body)))
    return [(a, b) for a, b in spans if body[a:b].strip()]


def cited_sentences(body: str, index: CitationIndex) -> list[CitedSentence]:
    """The sentences of `body` that carry a citation, in order (see the module doc)."""
    matches = merge_adjacent(body, find_citations(body, index))
    if not matches:
        return []
    # Markers blanked (same length, offsets kept): a marker written after a full stop
    # then lies between two sentences instead of joining them.
    masked = list(body)
    for match in matches:
        masked[match.start : match.end] = " " * (match.end - match.start)
    blank = "".join(masked)
    out: list[CitedSentence] = []
    for p_start, p_end in _paragraphs(body):
        inside = [m for m in matches if p_start <= m.start < p_end]
        if not inside or _NOT_PROSE_RE.match(body[p_start:p_end]):
            continue
        sentences = [(p_start + a, p_start + b) for a, b in sentence_spans(blank[p_start:p_end])]
        if not sentences:
            continue
        keys: list[list[str]] = [[] for _ in sentences]
        for match in inside:
            # The sentence the marker stands in, else the last one that ends before it.
            at = next((i for i, (a, b) in enumerate(sentences) if a <= match.start < b), None)
            if at is None:
                at = max([i for i, (_a, b) in enumerate(sentences) if b <= match.start] or [0])
            for key in match.keys:
                canonical = index.canonical(key)
                if canonical not in keys[at]:
                    keys[at].append(canonical)
        plain = [_plain(blank[a:b]) for a, b in sentences]
        for i, (a, b) in enumerate(sentences):
            if keys[i] and plain[i]:
                out.append(CitedSentence(
                    start=a, end=b, text=plain[i], keys=tuple(keys[i]),
                    previous=plain[i - 1] if i > 0 else "", following=plain[i + 1] if i + 1 < len(plain) else "",
                ))
    return out


@dataclass
class Excerpts:
    """What each citation key names (see the module doc). `context`: the
    retrieved excerpts of the section as its author saw them."""

    context: str = ""
    kb: "KnowledgeBase | None" = None
    _shown: dict[str, str] = field(default_factory=dict, init=False, repr=False)
    _chunks: dict[str, int] | None = field(default=None, init=False, repr=False)

    def __post_init__(self) -> None:
        self._shown = excerpts_by_key(self.context)

    def _chunk_index(self) -> dict[str, int]:
        if self._chunks is None:
            self._chunks = {c.cite_key: i for i, c in enumerate(self.kb.chunks)} if self.kb is not None else {}
        return self._chunks

    def origin(self, key: str) -> str:
        """`shown` (the writer's excerpt), `kb` (the chunk or page from the
        knowledge base) or `none` (cannot be checked)."""
        if key in self._shown:
            return "shown"
        return "kb" if self._from_kb(key, "") is not None else "none"

    def get(self, key: str, sentence: str = "") -> str | None:
        """The excerpt `key` names; `sentence` picks the window of an over-long chunk."""
        return self._shown.get(key) or self._from_kb(key, sentence)

    def _from_kb(self, key: str, sentence: str) -> str | None:
        if self.kb is None:
            return None
        position = self._chunk_index().get(key)
        if position is not None:
            return expand_excerpt(self.kb.chunks, position, sentence, EXCERPT_CHARS)
        parsed = parse_kb_key(key)
        if parsed is None or not parsed.source_level or parsed.kind not in ("page", "slide"):
            return None  # a whole source, or a key the knowledge base does not have
        texts = [
            c.text for c in self.kb.chunks
            if c.source_id == parsed.source_id and (c.page if parsed.kind == "page" else c.slide) == parsed.number
        ]
        return "\n\n".join(texts)[: EXCERPT_CHARS * 2] or None


@dataclass(frozen=True)
class CitedPair:
    """One citation of one sentence, with the excerpt its key names."""

    sentence: CitedSentence
    key: str
    excerpt: str


def cited_pairs(body: str, index: CitationIndex, excerpts: Excerpts) -> tuple[list[CitedPair], list[tuple[CitedSentence, str]]]:
    """Every (sentence, key) citation of `body`: those whose excerpt is known,
    and those that cannot be checked (a whole source, a key with no text)."""
    checkable: list[CitedPair] = []
    unchecked: list[tuple[CitedSentence, str]] = []
    for sentence in cited_sentences(body, index):
        for key in sentence.keys:
            text = excerpts.get(key, sentence.text)
            if text and text.strip():
                checkable.append(CitedPair(sentence, key, text.strip()))
            else:
                unchecked.append((sentence, key))
    return checkable, unchecked


def render_claims(pairs: list[CitedPair]) -> tuple[str, str, list[tuple[int, str]]]:
    """The judge's listing: (claims, excerpts, the (claim number, excerpt
    label) of each pair). Each excerpt is listed once, each sentence once."""
    labels: dict[str, str] = {}
    claim_of: dict[tuple[int, int], int] = {}
    excerpt_lines: list[str] = []
    claims: dict[int, list[str]] = {}
    claim_text: dict[int, CitedSentence] = {}
    order: list[tuple[int, str]] = []
    for pair in pairs:
        if pair.excerpt not in labels:
            labels[pair.excerpt] = f"E{len(labels) + 1}"
            excerpt_lines.append(f"[{labels[pair.excerpt]}]\n<<<\n{pair.excerpt}\n>>>")
        number = claim_of.setdefault((pair.sentence.start, pair.sentence.end), len(claim_of) + 1)
        claim_text[number] = pair.sentence
        label = labels[pair.excerpt]
        if label not in claims.setdefault(number, []):
            claims[number].append(label)
        order.append((number, label))
    claim_lines = []
    for number, cited in claims.items():
        sentence = claim_text[number]
        lines = [f"{number}. Claim: {sentence.text}", f"   Cites: {', '.join(cited)}"]
        if sentence.previous:
            lines.append(f"   (Sentence before: {sentence.previous})")
        if sentence.following:
            lines.append(f"   (Sentence after: {sentence.following})")
        claim_lines.append("\n".join(lines))
    return "\n\n".join(claim_lines), "\n\n".join(excerpt_lines), order


CITATION_SUPPORT = Agent("book/citation_support", CitationSupport, "book.citation_support", temperature=0.0)


async def judge_support(
    llm: "LLMClient", pairs: list[CitedPair], *, model: str | None = None, reasoning_effort: str | None = None,
    node_key: str | None = None,
) -> list[SupportVerdict | None]:
    """The judge's verdict on each pair, aligned with `pairs` (None: it gave
    none for that pair). One request for all of them; nothing to judge, none."""
    if not pairs:
        return []
    claims, listing, order = render_claims(pairs)
    out = await CITATION_SUPPORT.run(
        llm, {"claims": claims, "excerpts": listing}, node_key=node_key, model=model, reasoning_effort=reasoning_effort,
    )
    verdicts = {(v.claim, v.excerpt.strip().strip("[]").upper()): v for v in out.verdicts}
    return [verdicts.get(position) for position in order]
