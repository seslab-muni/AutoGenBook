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
- `judge_support`: one request per section asks, per (sentence, excerpt),
  `supported` / `partial` / `unsupported`.

The engine check (`SupportCheck`) flags `unsupported` only by default and
leaves `partial` a status of its own with no card (issue #387: on the labelled
set of docs/ENGINE_REWRITE.md A.9 only 30 % of those pairs are supported). The
two-stage check (`AUTOGENBOOK_CITATION_CHECK_TWO_STAGE=1`, issue #461) asks
the pairs stage 1 calls `partial` again of a second model, whose `unsupported`
is flagged and whose `partial` is a minor missing-detail card: on the labelled
drafts precision 0.95, recall 0.88 against 1.00 and 0.36, but on the two bench
books it did not raise the share of supported final citations (A.9), so it is
off by default. A flagged sentence is a
major `unsupported_citation` review issue: the review pass adds it beside the
reviewer's, the revision answers it (and retrieves with the sentence as a
query), the re-check after each round decides whether it is fixed and finds
the ones a round made, and the finished text is checked once more so none is
left unflagged (`replace_support_issues`).

A revision that answers it by removing the citation and keeping the sentence
has not given the claim a source (issue #363): the sentence becomes a major
`unsupported_claim` issue for the author (`claim_issue`), and the round's
record says `citation_removed`, not `fixed`. In the default loop it earns no
revision round of its own: finding support elsewhere or rewriting the claim is
not this check's.
"""

from __future__ import annotations

import difflib
import hashlib
import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from engine.agents.base import Agent
from engine.agents.models import (
    GROUNDING_TYPES, SERIOUS, UNSUPPORTED_CLAIM, CitationSupport, IssueCheck, ReviewIssue, SectionReview, SectionVerification, SupportVerdict,
)
from engine.assemble.citations import CitationIndex, find_citations, merge_adjacent
from engine.retrieval.chunking import sentence_spans
from engine.retrieval.context import best_window, excerpts_by_key, expand_excerpt, sanitize
from engine.retrieval.ids import parse_kb_key
from engine.util.anchors import resolve_quote

if TYPE_CHECKING:
    from engine.llm.client import LLMClient
    from engine.retrieval.kb import KnowledgeBase

_LINE_RE = re.compile(r"[^\n]*\n?")
# Lines that are not prose: headings, figures, table rows, display math, code fences, HTML.
_NOT_PROSE_RE = re.compile(r"^\s*(#{1,6}\s|!\[|\||\$\$|```|~~~|<)")
# A list item opens a segment of its own; its text starts after the bullet.
_LIST_ITEM_RE = re.compile(r"^\s*(?:(?P<bullet>[-*+]\s+)|\d+[.)]\s+)")
# Emphasis and code marks, blanked only to find sentence ends: a sentence may open with `**`.
_MARKS_RE = re.compile(r"[*_`]")
# Lines of an excerpt that would read as the judge listing's own delimiters.
_MARKER_RE = re.compile(r"\[(?:kb_|web_|RID:)[^\]]*\]")
_DELIMITER_RE = re.compile(r"^(<<<|>>>|\[E\d+\])", re.MULTILINE)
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
    # The citation markers attached to it: (start, end, their keys as written), in order.
    markers: tuple[tuple[int, int, tuple[str, ...]], ...] = ()
    # The block it stands in (a paragraph, a list item from after its bullet, a line that is not prose).
    segment: tuple[int, int] = (0, 0)


def _plain(text: str) -> str:
    """A sentence with its markers blanked: whitespace collapsed, no space before punctuation."""
    return re.sub(r"\s+([.,;:!?…)])", r"\1", re.sub(r"\s+", " ", text).strip())


def _segments(body: str) -> list[tuple[int, int, bool]]:
    """`(start, end, prose)` blocks of `body`: a paragraph's run of prose lines,
    a list item (from after its bullet), or one line that is not prose (a
    display-math block from its `$$` to the closing one)."""
    out: list[tuple[int, int, bool]] = []
    current: list[int] | None = None  # [start, end] of the prose segment being built
    in_math = False
    for match in _LINE_RE.finditer(body):
        start, line = match.start(), match.group().rstrip("\n")
        if not match.group():
            break
        end = start + len(line)
        stripped = line.strip()
        if in_math:  # inside a display-math block: up to the line that closes it
            out.append((start, end, False))
            in_math = not stripped.endswith("$$")
            continue
        if _NOT_PROSE_RE.match(line):
            current = None
            out.append((start, end, False))
            # `$$` alone, or `$$ a = b` without its closing `$$`, opens a block.
            in_math = stripped.startswith("$$") and (stripped == "$$" or not stripped[2:].endswith("$$"))
            continue
        if not line.strip():
            current = None
            continue
        item = _LIST_ITEM_RE.match(line)
        if item or current is None:
            # A bullet is dropped from the claim; a number is kept ("2. světová válka ...").
            out.append((start + (item.end() if item and item.group("bullet") else 0), end, True))
            current = [len(out) - 1]
        else:
            seg_start, _end, _prose = out[current[0]]
            out[current[0]] = (seg_start, end, True)
    return out


# The engine's blocks of a section, for the API's citation counts (issue #386, A3b).
segments = _segments


def _with_marks(text: str, start: int, end: int, low: int, high: int) -> tuple[int, int]:
    """A sentence span widened over the emphasis marks around it (`**Bold.**`)."""
    while start > low and text[start - 1] in "*_`":
        start -= 1
    while end < high and text[end] in "*_`":
        end += 1
    return start, end


def _masked(body: str, matches: list[Any]) -> tuple[str, str]:
    """`body` with its markers blanked (same length, offsets kept: a marker
    written after a full stop then lies between two sentences instead of
    joining them), and that text with emphasis marks blanked too, to find
    sentence ends."""
    masked = list(body)
    for match in matches:
        masked[match.start : match.end] = " " * (match.end - match.start)
    blank = "".join(masked)
    return blank, _MARKS_RE.sub(" ", blank)


def _sentence_spans(body: str, index: CitationIndex) -> list[tuple[int, int]]:
    """Every sentence of `body`'s prose, cited or not, as `_cited` splits them."""
    blank, split = _masked(body, merge_adjacent(body, find_citations(body, index)))
    return [
        _with_marks(blank, p_start + a, p_start + b, p_start, p_end)
        for p_start, p_end, prose in _segments(body) if prose
        for a, b in sentence_spans(split[p_start:p_end])
    ]


def _cited(body: str, index: CitationIndex) -> tuple[list[CitedSentence], list[CitedSentence]]:
    """The cited sentences of prose, and the cited lines that are not prose
    (a heading, a table row, a caption: their citations cannot be checked)."""
    matches = merge_adjacent(body, find_citations(body, index))
    if not matches:
        return [], []
    blank, split = _masked(body, matches)
    out: list[CitedSentence] = []
    skipped: list[CitedSentence] = []
    for p_start, p_end, prose in _segments(body):
        inside = [m for m in matches if p_start <= m.start < p_end]
        if not inside:
            continue
        if not prose:
            keys = tuple(dict.fromkeys(index.canonical(k) for m in inside for k in m.keys))
            skipped.append(CitedSentence(
                start=p_start, end=p_end, text=_plain(blank[p_start:p_end]), keys=keys,
                markers=tuple((m.start, m.end, tuple(m.keys)) for m in inside), segment=(p_start, p_end),
            ))
            continue
        sentences = [_with_marks(blank, p_start + a, p_start + b, p_start, p_end) for a, b in sentence_spans(split[p_start:p_end])]
        if not sentences:
            continue
        keys: list[list[str]] = [[] for _ in sentences]
        markers: list[list[tuple[int, int, tuple[str, ...]]]] = [[] for _ in sentences]
        for match in inside:
            # The sentence the marker stands in, else the last one that ends before it.
            at = next((i for i, (a, b) in enumerate(sentences) if a <= match.start < b), None)
            if at is None:
                at = max([i for i, (_a, b) in enumerate(sentences) if b <= match.start] or [0])
            markers[at].append((match.start, match.end, tuple(match.keys)))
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
                    markers=tuple(markers[i]), segment=(p_start, p_end),
                ))
    return out, skipped


def cited_sentences(body: str, index: CitationIndex) -> list[CitedSentence]:
    """The sentences of `body`'s prose that carry a citation, in order (see the module doc)."""
    return _cited(body, index)[0]


@dataclass
class Excerpts:
    """What each citation key names (see the module doc). `context`: the
    retrieved excerpts of the section as its author saw them."""

    context: str = ""
    kb: "KnowledgeBase | None" = None
    # Excerpts known from elsewhere: what a section's citation record says it read (a section
    # re-checked after its leaf finished has no context any more), by (canonical key, sentence) -
    # an over-long chunk's window depends on the sentence - and, where the key read the same text
    # for every sentence, by (key, ""). The context wins.
    known: dict[tuple[str, str], str] = field(default_factory=dict)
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
        if key in self._shown or (key, "") in self.known:
            return "shown"
        return "kb" if self._from_kb(key, "") is not None else "none"

    def get(self, key: str, sentence: str = "") -> str | None:
        """The excerpt `key` names; `sentence` picks the window of an over-long chunk."""
        return (
            self._shown.get(key) or self.known.get((key, sentence)) or self.known.get((key, ""))
            or self._from_kb(key, sentence)
        )

    def shown(self, key: str) -> str | None:
        """The excerpt of `key` as the writer was shown it, if it was."""
        return self._shown.get(key)

    def whole(self, key: str) -> str | None:
        """All the text `key` names in the knowledge base, unwindowed: a chunk's text, or what
        lies on a page (or a slide) of a source (A5's quote check reads it)."""
        if self.kb is None:
            return None
        position = self._chunk_index().get(key)
        if position is not None:
            return self.kb.chunks[position].text
        parsed = parse_kb_key(key)
        if parsed is None or not parsed.source_level or parsed.kind not in ("page", "slide"):
            return None
        if parsed.kind == "page":
            parts = [p for c in self.kb.chunks if c.source_id == parsed.source_id for p in [page_text(c, parsed.number)] if p]
        else:
            parts = [c.text for c in self.kb.chunks if c.source_id == parsed.source_id and c.slide == parsed.number]
        return "\n\n".join(parts) or None

    def _from_kb(self, key: str, sentence: str) -> str | None:
        if self.kb is None:
            return None
        position = self._chunk_index().get(key)
        if position is not None:
            return sanitize(expand_excerpt(self.kb.chunks, position, sentence, EXCERPT_CHARS)) or None
        parsed = parse_kb_key(key)
        if parsed is None or not parsed.source_level or parsed.kind not in ("page", "slide"):
            return None  # a whole source, or a key the knowledge base does not have
        if parsed.kind == "page":
            parts = [
                part for c in self.kb.chunks if c.source_id == parsed.source_id
                for part in [page_text(c, parsed.number)] if part
            ]
            lang = next((c.lang for c in self.kb.chunks if c.source_id == parsed.source_id), "en")
        else:
            chunks = [c for c in self.kb.chunks if c.source_id == parsed.source_id and c.slide == parsed.number]
            parts = [c.text for c in chunks]
            lang = chunks[0].lang if chunks else "en"
        if not parts:
            return None
        text = best_window("\n\n".join(parts), sentence, EXCERPT_CHARS * 2, lang)
        return sanitize(text) or None


# How far a sentence cut by a page break may reach into the other page (characters, each side).
REACH = 200
_STOP_RE = re.compile(r"[.!?…][\"'”’»)\]]*\s")


def page_text(chunk: Any, page: int) -> str:
    """The part of `chunk` that lies on `page` (issue #392): a chunk starts on its `page`, and a
    paragraph glued across a page break carries the next page's first lines - those belong to that
    page, not to the one it starts on. A chunk extracted before page breaks were kept has none: all
    of it counts as its own page, as before."""
    breaks = sorted(getattr(chunk, "page_breaks", ()) or ())
    if not breaks:
        return chunk.text if chunk.page == page else ""
    # A sentence the break cuts counts for both pages (a citation of it by either page reads it
    # whole; a word hyphenated across the break is inside it).
    sentences = sentence_spans(chunk.text)

    def widen(offset: int) -> tuple[int, int]:
        """The sentence around the break, within REACH characters on either side; past that (a
        sentence splitter that does not stop at a footnote marker such as `[ 12 ]`), cut at the
        nearest full stop followed by a space, else at the break."""
        for start, end in sentences:
            if start < offset < end:
                break
        else:
            return offset, offset
        if start < offset - REACH:
            ends = [m.end() for m in _STOP_RE.finditer(chunk.text, offset - REACH, offset)]
            start = ends[-1] if ends else offset
        if end > offset + REACH:
            stop = _STOP_RE.search(chunk.text, offset, offset + REACH)
            end = stop.end() if stop else offset
        return start, end

    spans: list[tuple[int, int, int]] = []  # (start, end, page)
    at, current = 0, chunk.page
    for offset, next_page in breaks:
        if next_page == current:
            continue  # a second glue on the same page: no page change here
        cut_start, cut_end = widen(offset)
        spans.append((at, cut_end, current))
        at, current = cut_start, next_page
    spans.append((at, len(chunk.text), current))
    return " ".join(chunk.text[a:b].strip() for a, b, p in spans if p == page and b > a).strip()


@dataclass(frozen=True)
class CitedPair:
    """One citation of one sentence, with the excerpt its key names."""

    sentence: CitedSentence
    key: str
    excerpt: str


def cited_pairs(body: str, index: CitationIndex, excerpts: Excerpts) -> tuple[list[CitedPair], list[tuple[CitedSentence, str]]]:
    """Every (sentence, key) citation of `body`: those whose excerpt is known,
    and those that cannot be checked (a whole source, a key with no text, a
    citation outside prose)."""
    checkable: list[CitedPair] = []
    sentences, skipped = _cited(body, index)
    unchecked: list[tuple[CitedSentence, str]] = [(line, key) for line in skipped for key in line.keys]
    for sentence in sentences:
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
            excerpt_lines.append(f"[{labels[pair.excerpt]}]\n<<<\n{_DELIMITER_RE.sub(r' \1', pair.excerpt)}\n>>>")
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
# Stage 2 of the two-stage check (issue #461): the same question, its own ledger label.
CITATION_SUPPORT_SECOND = Agent("book/citation_support", CitationSupport, "book.citation_support_second", temperature=0.0)


async def judge_support(
    llm: "LLMClient", pairs: list[CitedPair], *, model: str | None = None, reasoning_effort: str | None = None,
    node_key: str | None = None, agent: Agent | None = None, max_tokens: int | None = None,
) -> list[SupportVerdict | None]:
    """The judge's verdict on each pair, aligned with `pairs` (None: it gave
    none for that pair). One request for all of them; nothing to judge, none.
    `agent`: the same judge under another ledger label (default: the citation check's)."""
    if not pairs:
        return []
    claims, listing, order = render_claims(pairs)
    out = await (agent or CITATION_SUPPORT).run(
        llm, {"claims": claims, "excerpts": listing}, node_key=node_key, model=model, reasoning_effort=reasoning_effort,
        max_tokens=max_tokens,
    )
    verdicts: dict[tuple[int, str], SupportVerdict] = {}
    for verdict in out.verdicts:  # "E2", "[e2]", "Excerpt 2"; a repeated verdict: the first counts
        number = re.search(r"\d+", verdict.excerpt)
        if number is not None:
            verdicts.setdefault((verdict.claim, f"E{int(number.group())}"), verdict)
    return [verdicts.get(position) for position in order]


# ------------------------------------------------------------ the engine check
UNSUPPORTED_CITATION = "unsupported_citation"
REQUIRED_FIX = (
    "Cite an excerpt that states this, or remove the citation and keep the sentence only as uncited general context, "
    "or remove or soften the claim. Do not keep the claim and its citation and only change a number, date or name to fit."
)
# A citation stage 2 found to state all of its sentence but one specific fact (issue #461): the fix is
# one step, and the judge's reason names the fact.
DETAIL_FIX = "Cite an excerpt that states this detail, or remove the detail from the sentence."
# Read by the author and, when another round runs, by the reviser.
CLAIM_FIX = (
    "Cite an excerpt that states this sentence, or soften or remove the claim. "
    "General context that needs no source may stay as it is."
)
CLAIM_NOTE = "The citation was removed and nothing cited instead: the sentence has no source now."
STILL_UNCITED = "The sentence still has no source."
# Issues that already speak for a sentence: the check adds none of its own beside them.
_TAKEN_TYPES = GROUNDING_TYPES | {UNSUPPORTED_CLAIM}
MAX_QUERIES = 2  # of a review's (up to three) retrieval queries, how many may be unsupported sentences


@dataclass(frozen=True)
class Checked:
    """A check of one text: the sentences whose cited excerpt does not state
    them, and the cited sentences (or lines) the check could not judge."""

    findings: list["Finding"]
    unchecked: list[CitedSentence]


@dataclass(frozen=True)
class Finding:
    """A sentence of a section with the cited keys whose excerpt does not state it. `detail`:
    every one of those keys states the sentence but one specific fact (the two-stage check's
    stage 2 said `partial`, issue #461)."""

    sentence: CitedSentence
    keys: tuple[str, ...]
    reasons: tuple[str, ...]
    detail: bool = False


def _pair_id(pair: CitedPair) -> str:
    return hashlib.sha256(f"{pair.sentence.text}\x1f{pair.key}\x1f{pair.excerpt}".encode()).hexdigest()


class SupportCheck:
    """A run's citation check: each (sentence, key, excerpt) is judged once,
    so a later check of the same section only asks about what changed.

    Stage 1 (`model`, `reasoning_effort`; None: the run's main model and
    global effort) judges every pair. With `second_model` (the two-stage
    check, issue #461) the pairs stage 1 calls `partial` are asked again of
    that model, and its verdict decides: `supported` passes, `unsupported`
    is flagged, `partial` is flagged as a missing detail. Without it, today's
    single-stage check: only `unsupported` is flagged and `partial` stays a
    status of its own. A pair a stage gives no verdict is asked again at the
    next check (stage 2's leaves it `partial`, not flagged, until then)."""

    def __init__(
        self, *, model: str | None = None, reasoning_effort: str | None = None, second_model: str | None = None,
        second_effort: str | None = None, second_max_tokens: int | None = None,
    ) -> None:
        self.model = model
        self.reasoning_effort = reasoning_effort
        self.second_model = second_model or None
        self.second_effort = second_effort
        # A thinking model can run on: its whole answer (thinking included) is capped, and a capped
        # answer is no verdict - the pair stays `partial`, unflagged, and is asked again next check.
        self.second_max_tokens = second_max_tokens
        self._verdicts: dict[str, SupportVerdict] = {}
        self._second: dict[str, SupportVerdict] = {}
        # This process's requests, pairs judged, of them unsupported, pairs the judge gave no
        # verdict on (asked again at the next check), sentences left flagged in finished sections,
        # and flagged sentences a revision left without a citation (`unsupported_claim` issues).
        # The two-stage check adds its stage 2: requests, pairs, of them flagged as a missing detail
        # or unsupported, and pairs it gave no verdict on.
        self.stats: dict[str, int] = {"requests": 0, "judged": 0, "unsupported": 0, "no_verdict": 0, "flagged": 0, "uncited": 0}
        if self.second_model:
            self.stats.update({
                "second_requests": 0, "second_judged": 0, "second_detail": 0, "second_unsupported": 0, "second_no_verdict": 0,
                "second_failed": 0,  # requests that failed or were cut off: their pairs stay partial (run_meta shows it)
            })

    @classmethod
    def from_settings(cls, settings: Any) -> "SupportCheck":
        """The check a run's `CitationCheckSettings` describe (`engine.config`)."""
        return cls(
            reasoning_effort=settings.effort, second_model=settings.second_model if settings.two_stage else None,
            second_effort=settings.second_effort, second_max_tokens=settings.second_max_tokens,
        )

    @property
    def rule(self) -> dict[str, Any]:
        """The rule this check judges by, for the run's record (`run_meta.json`)."""
        rule: dict[str, Any] = {"model": self.model, "effort": self.reasoning_effort}
        if self.second_model:
            rule["second"] = {"model": self.second_model, "effort": self.second_effort}
        return rule

    async def unsupported(
        self, body: str, context: str, index: CitationIndex, kb: "KnowledgeBase | None", *, llm: "LLMClient", node_key: str | None = None,
        known: dict[tuple[str, str], str] | None = None,
    ) -> Checked:
        """The sentences of `body` with a citation whose excerpt does not state
        them, in order. A pair the judge gives no verdict on is not flagged
        now and is asked about again at the next check. `known`: see `Excerpts`."""
        pairs, unchecked = cited_pairs(body, index, Excerpts(context, kb, known or {}))
        await self.judge_pairs(llm, pairs, node_key=node_key)
        by_sentence: dict[tuple[int, int], tuple[CitedSentence, list[str], list[str], list[bool]]] = {}
        for pair in pairs:
            verdict = self.verdict(pair)
            if verdict is None or verdict.verdict != "unsupported":
                continue
            _s, keys, reasons, details = by_sentence.setdefault((pair.sentence.start, pair.sentence.end), (pair.sentence, [], [], []))
            keys.append(pair.key)
            details.append(self.missing_detail(pair))
            if verdict.reason.strip() and verdict.reason.strip() not in reasons:
                reasons.append(verdict.reason.strip())
        findings = [Finding(s, tuple(keys), tuple(reasons), detail=all(details)) for s, keys, reasons, details in by_sentence.values()]
        return Checked(findings, list(dict.fromkeys(s for s, _key in unchecked)))

    async def judge_pairs(self, llm: "LLMClient", pairs: list[CitedPair], *, node_key: str | None = None) -> list[SupportVerdict | None]:
        """The check's verdict on each pair (see `verdict`), asking only what this check has not
        judged yet: one stage-1 request for the new pairs, one stage-2 request for the new
        `partial` ones."""
        todo = list({_pair_id(p): p for p in pairs if _pair_id(p) not in self._verdicts}.values())
        if todo:
            verdicts = await judge_support(llm, todo, model=self.model, reasoning_effort=self.reasoning_effort, node_key=node_key)
            self.stats["requests"] += 1
            self.stats["judged"] += len(todo)
            self.stats["unsupported"] += sum(1 for v in verdicts if v is not None and v.verdict == "unsupported")
            self.stats["no_verdict"] += sum(1 for v in verdicts if v is None)
            for pair, verdict in zip(todo, verdicts):
                if verdict is not None:
                    self._verdicts[_pair_id(pair)] = verdict
        if self.second_model:
            await self._second_stage(pairs, llm=llm, node_key=node_key)
        return [self.verdict(p) for p in pairs]

    def first_verdict(self, pair: CitedPair) -> SupportVerdict | None:
        """Stage 1's verdict on `pair`, if it gave one."""
        return self._verdicts.get(_pair_id(pair))

    async def _second_stage(self, pairs: list[CitedPair], *, llm: "LLMClient", node_key: str | None) -> None:
        """Stage 2 for the pairs stage 1 called `partial` and stage 2 has not judged yet: one request."""
        todo = list({
            _pair_id(p): p for p in pairs
            if _pair_id(p) not in self._second and (v := self._verdicts.get(_pair_id(p))) is not None and v.verdict == "partial"
        }.values())
        if not todo:
            return
        self.stats["second_requests"] += 1
        try:
            verdicts = await judge_support(
                llm, todo, model=self.second_model, reasoning_effort=self.second_effort, node_key=node_key,
                agent=CITATION_SUPPORT_SECOND, max_tokens=self.second_max_tokens,
            )
        except Exception:  # noqa: BLE001 - a capped or failed stage 2 leaves its pairs partial, never the check failed
            self.stats["second_failed"] += 1
            self.stats["second_no_verdict"] += len(todo)
            return
        self.stats["second_judged"] += len(todo)
        self.stats["second_detail"] += sum(1 for v in verdicts if v is not None and v.verdict == "partial")
        self.stats["second_unsupported"] += sum(1 for v in verdicts if v is not None and v.verdict == "unsupported")
        self.stats["second_no_verdict"] += sum(1 for v in verdicts if v is None)
        for pair, verdict in zip(todo, verdicts):
            if verdict is not None:
                self._second[_pair_id(pair)] = verdict

    def verdict(self, pair: CitedPair) -> SupportVerdict | None:
        """The check's verdict on `pair` in this run, if it gave one: stage 1's, or for a pair it
        called `partial`, stage 2's decision - `supported`, or `unsupported` (a stage-2 `partial`,
        a missing detail, is flagged too: `missing_detail`)."""
        first = self._verdicts.get(_pair_id(pair))
        if first is None or not self.second_model or first.verdict != "partial":
            return first
        second = self._second.get(_pair_id(pair))
        if second is None:
            return first  # stage 2 has not answered: partial, not flagged, asked again at the next check
        if second.verdict == "supported":
            return second.model_copy(update={"reason": ""})
        return second.model_copy(update={"verdict": "unsupported"})

    def missing_detail(self, pair: CitedPair) -> bool:
        """Flagged because stage 2 found the excerpt to state all of the sentence but one specific fact."""
        second = self._second.get(_pair_id(pair)) if self.second_model else None
        first = self._verdicts.get(_pair_id(pair))
        return second is not None and second.verdict == "partial" and first is not None and first.verdict == "partial"

    def remember_verdict(self, pair: CitedPair, verdict: SupportVerdict) -> None:
        """A verdict the judge gave outside `unsupported` (A2b's repair), kept like its own: a later
        check of the same pair reuses it, no request."""
        self._verdicts[_pair_id(pair)] = verdict

    def remember(self, record: Any, index: CitationIndex) -> int:
        """Take the verdicts a section's citation record holds as this
        process's (`--check-citations`, issue #386): a pair judged by an
        earlier run - the same sentence, key and excerpt - keeps its verdict
        without a request; only what an author added or changed since is
        judged. Returns how many it took."""
        taken = 0
        citations = record.get("citations") if isinstance(record, dict) else None
        for citation in citations if isinstance(citations, list) else []:
            if not isinstance(citation, dict) or not isinstance(citation.get("sentence"), str):
                continue
            for key in citation.get("keys") or []:
                if not isinstance(key, dict) or key.get("verdict") not in ("supported", "partial", "unsupported"):
                    continue
                if not (isinstance(key.get("key"), str) and isinstance(key.get("excerpt"), str) and key["excerpt"].strip()):
                    continue
                pair_id = hashlib.sha256(
                    f"{citation['sentence']}\x1f{index.canonical(key['key'])}\x1f{key['excerpt'].strip()}".encode()
                ).hexdigest()
                if pair_id not in self._verdicts:
                    reason = key.get("reason") if isinstance(key.get("reason"), str) else ""
                    verdict = SupportVerdict(claim=0, excerpt="E0", verdict=key["verdict"], reason=reason)
                    if key.get("missing_detail") is True and key["verdict"] == "unsupported":
                        # The two-stage check's missing detail: stage 1 said partial, stage 2 partial. A
                        # single-stage check reads it as the partial it is, not as unsupported.
                        self._verdicts[pair_id] = verdict.model_copy(update={"verdict": "partial"})
                        if self.second_model:
                            self._second[pair_id] = verdict.model_copy(update={"verdict": "partial"})
                    else:
                        # A single-stage record's `partial` goes to stage 2 at this check, once.
                        self._verdicts[pair_id] = verdict
                    taken += 1
        return taken


# ------------------------------------------------------- the citation record
def citation_records(
    body: str, context: str, index: CitationIndex, kb: "KnowledgeBase | None", check: SupportCheck | None,
    known: dict[tuple[str, str], str] | None = None,
) -> list[dict[str, Any]]:
    """What stands behind each citation of the finished `body` (issue #367):
    per marker (a cluster of keys) its place, the sentence it belongs to
    (`sentence`, without markers), the whole block it stands in (`span`: the
    paragraph, the list item after its bullet or the line - the judge reads the
    sentence with its neighbours; the marker starts at `at` in it), and per key
    the excerpt it names - as the check reads it: the writer's excerpt under
    that key, else the knowledge-base chunk or page, never a new search - and
    the check's verdict (`supported` / `partial` / `unsupported`; null: not
    judged - a whole source, a key with no text, a line that is not prose, the
    check off or failed). `reason` is the judge's, for a verdict that is not
    `supported`. The engine writes it, the API serves it: any later edit of the
    block (its `span` no longer a whole block of the text) makes its citations
    unchecked. `known`: see `Excerpts`."""
    excerpts = Excerpts(context, kb, known or {})
    sentences, lines = _cited(body, index)
    out: list[dict[str, Any]] = []
    for sentence in sorted([*sentences, *lines], key=lambda s: s.start):
        prose = sentence in sentences
        for start, end, written in sentence.markers:
            a, b = sentence.segment
            keys = []
            for token in written:
                key = index.canonical(token)
                text = (excerpts.get(key, sentence.text) or "").strip()
                pair = CitedPair(sentence, key, text)
                verdict = check.verdict(pair) if check is not None and text and prose else None
                entry = {
                    "key": token, "excerpt": text, "verdict": verdict.verdict if verdict is not None else None,
                    "reason": verdict.reason.strip() if verdict is not None and verdict.verdict != "supported" else "",
                }
                if verdict is not None and check is not None and check.missing_detail(pair):
                    entry["missing_detail"] = True  # flagged: every fact but one stated (issue #461)
                keys.append(entry)
            out.append({
                "start": start, "end": end, "sentence": sentence.text, "span": body[a:b], "at": start - a, "keys": keys,
            })
    return out


def recorded_excerpts(record: Any, index: CitationIndex) -> dict[tuple[str, str], str]:
    """The excerpts a section's citation record says the engine read, for
    `Excerpts.known`: by (canonical key, sentence), and by (key, "") where
    the key read the same text for every sentence. A re-check of the section
    after its leaf finished (a consistency patch) reads them again, so an
    unchanged citation keeps its verdict without a new request."""
    out: dict[tuple[str, str], str] = {}
    texts: dict[str, set[str]] = {}
    citations = record.get("citations") if isinstance(record, dict) else None
    for citation in citations if isinstance(citations, list) else []:
        if not isinstance(citation, dict):
            continue
        sentence = citation.get("sentence") if isinstance(citation.get("sentence"), str) else ""
        for key in citation.get("keys") or []:
            if isinstance(key, dict) and isinstance(key.get("key"), str) and isinstance(key.get("excerpt"), str) and key["excerpt"]:
                canonical = index.canonical(key["key"])
                out.setdefault((canonical, sentence), key["excerpt"])
                texts.setdefault(canonical, set()).add(key["excerpt"])
    for canonical, seen in texts.items():
        if len(seen) == 1:
            out[(canonical, "")] = next(iter(seen))
    return out



def _where(key: str, index: CitationIndex) -> str:
    ref = index.lookup(key)
    if ref is None:
        return key
    loc = ref.loc.split(",")[0].strip() if ref.loc else ""
    return f"{ref.file_name or ref.title or key}{', ' + loc if loc else ''}"


def _severity(finding: Finding) -> str:
    """A check card's severity: a missing detail is minor (no round of its own), the rest major."""
    return "minor" if finding.detail else "major"


def support_issue(finding: Finding, body: str, index: CitationIndex) -> ReviewIssue:
    """The review issue for one sentence: its quote is the sentence as `body` has it."""
    sources = "; ".join(_where(k, index) for k in finding.keys)
    noun = "excerpt" if len(finding.keys) == 1 else "excerpts"
    reason = " ".join(finding.reasons)
    quote = body[finding.sentence.start : finding.sentence.end]
    if finding.detail:
        # A missing detail is the author's card, minor: it never forces a revision round, and a round
        # that runs anyway shows it to the reviser (on the English bench book a second round meant for
        # it settled it once in two, docs/ENGINE_REWRITE.md A.9, issue #461).
        verb = "states" if len(finding.keys) == 1 else "state"
        missing = reason or "one specific detail of it (the check gave no reason)."
        return ReviewIssue(
            type=UNSUPPORTED_CITATION, severity=_severity(finding),
            description=f"The cited {noun} ({sources}) {verb} the rest of this sentence, but not: {missing}",
            required_fix=DETAIL_FIX, quote=quote,
        )
    return ReviewIssue(
        type=UNSUPPORTED_CITATION, severity="major",
        description=f"The cited {noun} ({sources}) does not state this sentence.{' ' + reason if reason else ''}",
        required_fix=REQUIRED_FIX, quote=quote,
    )


def _span(body: str, quote: str) -> tuple[int, int] | None:
    if not quote.strip():
        return None
    anchor = resolve_quote(body, quote)
    return (anchor["start"], anchor["end"]) if anchor["start"] is not None else None


def _without_markers(text: str, index: CitationIndex) -> str:
    """`text` with its citation markers removed."""
    parts, last = [], 0
    for match in find_citations(text, index):
        parts.append(text[last : match.start])
        last = match.end
    parts.append(text[last:])
    return _plain("".join(parts))


def _sentence_span(
    body: str, issue: ReviewIssue, index: CitationIndex, sentences: list[tuple[int, int]],
) -> tuple[int, int] | None:
    """The sentence of `body` (one of `sentences`) that is the sentence of a
    citation issue: found by its quote without markers (a revision that
    removed or replaced them, the usual case), else as written; then widened
    or clipped to the one sentence it overlaps most. A quote matched with its
    markers would otherwise reach over to a cited neighbour's marker (the
    marker text is long and alike), and the sentence would pass as cited. A
    span outside prose is returned as found."""
    bare = _without_markers(issue.quote, index)
    span = _span(body, bare) if bare and bare != _plain(issue.quote) else None
    if span is None:
        span = _span(body, issue.quote)
    if span is None:
        return None
    best, overlap = None, 0
    for sentence in sentences:
        shared = min(span[1], sentence[1]) - max(span[0], sentence[0])
        if shared > overlap:
            best, overlap = sentence, shared
    return best or span


def _meets(a: tuple[int, int] | None, b: tuple[int, int] | None) -> bool:
    return a is not None and b is not None and a[0] < b[1] and b[0] < a[1]


def _overlaps(span: tuple[int, int] | None, sentence: CitedSentence) -> bool:
    return _meets(span, (sentence.start, sentence.end))


def _taken(issues: list[ReviewIssue], body: str) -> list[tuple[int, int] | None]:
    return [_span(body, i.quote) for i in issues if i.type.strip().lower() in _TAKEN_TYPES]


def _new_issues(findings: list[Finding], body: str, index: CitationIndex, existing: list[ReviewIssue]) -> list[ReviewIssue]:
    """Issues for `findings` that no grounding or citation issue in `existing` already quotes."""
    taken = _taken(existing, body)
    return [support_issue(f, body, index) for f in findings if not any(_overlaps(span, f.sentence) for span in taken)]


def with_support_issues(review: SectionReview, findings: list[Finding], body: str, index: CitationIndex) -> SectionReview:
    """`review` with an issue per finding (not one the reviewer already
    raised on the same sentence), and the unsupported sentences as the first
    retrieval queries: the revision gets excerpts that may state them."""
    added = _new_issues(findings, body, index, review.issues)
    if not added:
        return review
    if not any(i.severity in SERIOUS for i in added):  # only missing details: cards, no round of their own
        return review.model_copy(update={"issues": [*review.issues, *added]})
    queries = list(dict.fromkeys([f.sentence.text for f in findings if not f.detail][:MAX_QUERIES] + review.retrieval_queries))[:3]
    return review.model_copy(update={"ok_to_keep": False, "issues": [*review.issues, *added], "retrieval_queries": queries})


def claim_issue(issue: ReviewIssue, quote: str, index: CitationIndex) -> ReviewIssue:
    """The `unsupported_claim` issue for the sentence `quote` of the revised
    text, whose citation issue `issue` the revision answered by removing the
    citation and citing nothing instead."""
    keys = list(dict.fromkeys(index.canonical(k) for m in find_citations(issue.quote, index) for k in m.keys))
    sources = "; ".join(_where(k, index) for k in keys)
    noun = "excerpt" if len(keys) <= 1 else "excerpts"
    return ReviewIssue(
        type=UNSUPPORTED_CLAIM, severity="major",
        description=(
            f"The cited {noun}{f' ({sources})' if sources else ''} did not state this sentence, and the revision removed "
            "the citation without citing another: the sentence has no source now."
        ),
        required_fix=CLAIM_FIX, quote=quote,
    )


def _reworded(issue: ReviewIssue, findings: list[Finding], index: CitationIndex) -> int | None:
    """A finding that is the issue's sentence reworded: it cites one of the
    keys the issue's quote cites and reads mostly like it."""
    keys = {index.canonical(k) for m in find_citations(issue.quote, index) for k in m.keys}
    quote = _plain(_MARKER_RE.sub(" ", issue.quote))
    best, ratio = None, 0.5
    for i, finding in enumerate(findings):
        if keys & set(finding.keys):
            r = difflib.SequenceMatcher(None, quote, finding.sentence.text, autojunk=False).ratio()
            if r > ratio:
                best, ratio = i, r
    return best


def reconcile_support(
    previous: SectionReview, verification: SectionVerification, checked: Checked, body: str, index: CitationIndex,
) -> SectionVerification:
    """The verifier's verdict with the check's, on the check's issues of
    `previous` (`unsupported_citation` and `unsupported_claim`). Where the
    revised `body` still has the issue's sentence (its quote as written or
    without its markers, else reworded with one of its keys):

    - among the findings: open;
    - cited, and the check finds it supported: fixed;
    - no citation left (issue #363): an `unsupported_citation` is fixed with
      `citation_removed` - the unsupported citation is gone, but the claim
      stands unsourced - and the sentence becomes a new `unsupported_claim`
      issue; an `unsupported_claim` stays open.

    Left to the verifier when the check cannot tell: the sentence is gone or
    rewritten past recognition, or it carries a citation the check could not
    judge. A finding no open issue covers is a new serious issue the revision
    made. The unsupported sentences lead the next round's retrieval queries."""
    findings = checked.findings
    prose = _sentence_spans(body, index)
    sentences, lines = _cited(body, index)
    cited = [*sentences, *lines]
    # Only a serious issue on the sentence stands in for the check's: `to_review` keeps no other new one.
    taken = _taken([i for i in verification.new_issues if i.severity in SERIOUS], body)
    checks = {c.id: c for c in verification.checks}
    covered: set[int] = set()
    claims: list[ReviewIssue] = []
    for number, issue in enumerate(previous.issues, start=1):
        if issue.type not in (UNSUPPORTED_CITATION, UNSUPPORTED_CLAIM):
            continue
        span = _sentence_span(body, issue, index, prose)
        hit = next((i for i, f in enumerate(findings) if _overlaps(span, f.sentence)), None)
        if hit is None and span is None:
            hit = _reworded(issue, findings, index)
        own = issue.type == UNSUPPORTED_CITATION and issue.required_fix.startswith((REQUIRED_FIX, DETAIL_FIX))
        if hit is not None and own and issue.severity in ("major", "minor") and issue.severity != _severity(findings[hit]):
            # Judged again as the other kind (a missing detail now, or now not stated at all): this card
            # is closed and the finding becomes a card of its own severity, so a detail never forces a
            # round and an unsupported sentence always does.
            checks[number] = IssueCheck(id=number, fixed=True, note="The check judged this sentence again; see its new card.")
            continue
        if hit is not None:
            covered.add(hit)
            finding = findings[hit]
            checks[number] = IssueCheck(
                id=number, fixed=False, quote=body[finding.sentence.start : finding.sentence.end],
                note=" ".join(finding.reasons) or "The cited excerpt still does not state this sentence.",
            )
            continue
        if span is None or any(_overlaps(span, s) for s in checked.unchecked):
            continue  # the check cannot tell: the verifier's verdict stands
        if any(_overlaps(span, s) for s in cited):
            checks[number] = IssueCheck(id=number, fixed=True)
            continue
        quote = body[span[0] : span[1]]
        if issue.type == UNSUPPORTED_CLAIM:
            checks[number] = IssueCheck(id=number, fixed=False, quote=quote, note=STILL_UNCITED)
            continue
        checks[number] = IssueCheck(id=number, fixed=True, quote=quote, note=CLAIM_NOTE).model_copy(update={"citation_removed": True})
        if not any(_meets(span, t) for t in taken):  # unless the verifier, or another claim, has the sentence
            claims.append(claim_issue(issue, quote, index))
            taken.append(span)
    still_open = [i for n, i in enumerate(previous.issues, start=1) if not checks.get(n, IssueCheck(id=n, fixed=False)).fixed]
    new_findings = [f for i, f in enumerate(findings) if i not in covered]
    serious_new = [i for i in verification.new_issues if i.severity in SERIOUS]  # what `to_review` keeps
    new = _new_issues(new_findings, body, index, [*still_open, *serious_new, *claims])
    open_sentences = [findings[i].sentence.text for i in sorted(covered)] + [f.sentence.text for f in new_findings]
    queries = list(dict.fromkeys(open_sentences[:MAX_QUERIES] + verification.retrieval_queries))[:3]
    return verification.model_copy(update={
        "checks": [checks[n] for n in sorted(checks)], "new_issues": [*verification.new_issues, *claims, *new], "retrieval_queries": queries,
    })


def replace_support_issues(
    review: dict[str, Any], checked: Checked, body: str, index: CitationIndex,
) -> tuple[dict[str, Any], int, int]:
    """A review file (`section_reviews/*.json`) on the final `body`, checked
    by `checked`: the check's `unsupported_citation` issues replaced by those
    of its findings, and an `unsupported_claim` issue dropped when its
    sentence is cited again and the check judged that citation (a finding of
    its own if unsupported). Kept while the sentence stands uncited, when its
    new citation could not be judged, and when the sentence cannot be found (a
    later pass changed or removed it: then a whole-section issue, never
    dropped unseen). Returns the review, its open citation issues and its open
    claim issues."""
    findings = checked.findings
    prose = _sentence_spans(body, index)
    sentences, lines = _cited(body, index)
    cited = [*sentences, *lines]

    def check_owned(issue: Any) -> bool:
        if not isinstance(issue, dict):
            return False
        if issue.get("type") == UNSUPPORTED_CITATION:
            return True
        if issue.get("type") != UNSUPPORTED_CLAIM:
            return False
        span = _sentence_span(body, ReviewIssue.model_validate(issue), index, prose)
        judged = not any(_overlaps(span, s) for s in checked.unchecked)
        return judged and any(_overlaps(span, s) for s in cited)

    issues = review.get("issues") or []
    kept = [i for i in issues if not check_owned(i)]
    others = [ReviewIssue.model_validate(i) for i in kept if isinstance(i, dict)]
    added = _new_issues(findings, body, index, others)
    updated = {**review, "issues": [*kept, *[i.model_dump() for i in added]]}
    if any(i.severity in SERIOUS for i in added):
        updated["ok_to_keep"] = False
    elif "revision_rounds" in review and len(kept) < len(issues) and not any(i.severity in SERIOUS for i in others):
        # A revised review's verdict is "nothing serious open" (`to_review`): with the check's issues
        # gone it holds again. A draft review's verdict is the reviewer's and stays.
        updated["ok_to_keep"] = True
    return updated, len(added), sum(1 for i in others if i.type == UNSUPPORTED_CLAIM)
