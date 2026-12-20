"""Which figures a section's writer is offered.

With a dense index (the usual case), a figure is a candidate for a section
when what it shows (its caption, description and context, embedded) is close
to the section's brief, and closer to it than to the brief of any other
section written in this run, give or take `BEST_MARGIN`: every figure goes to
the section it illustrates best. Sitting next to the evidence the section
retrieved (same source, same or adjacent page/slide) only ranks candidates:
measured on a 15-page Czech book written from 5 English sources (issue #264),
23 of the 29 figures on or next to a retrieved page did not fit the section
(mostly photos on a page retrieval chose for its text), and 5 of the 6 that
did were candidates by similarity anyway. Without a dense index, co-location
alone selects (`MIN_SCORE`). Figures with neither caption, description nor
context are never offered: the writer must know what it places.

Sections are drafted concurrently, so offers go through one reservation
book: a figure offered to one section is offered to another only when it
matches that one better (two drafts may then both place it; the book prints
it once, at the first placement, and the other's references still point to
it); once a draft is saved, what it did not place is free again and what it
placed is never offered again. The asyncio event loop is single-threaded, so
no lock is needed.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Callable, Mapping, Sequence

import numpy as np

from engine.figures.kb import RunFigure, RunFigures
from engine.figures.markers import table_markdown
from engine.retrieval.dense import DenseIndex, EmbeddingBackend, VectorCache, embed_documents
from engine.retrieval.types import Chunk, RetrievalItem

# Without a dense index: the co-location score a figure needs to be offered.
MIN_SCORE = 0.3
# With one: the cosine similarity (qwen3-embedding-4b) between a figure's text
# and a section's brief it needs, and how far below the figure's best section
# it may be. Measured on the book above: 12 of the 14 (section, figure) pairs
# a careful author would choose scored 0.45 or more; of the 24 pairs above
# 0.45 that did not fit, the best-section rule left 8, each ranked below a
# fitting figure of the same section (the writer skips what does not fit).
DENSE_FLOOR = 0.45
BEST_MARGIN = 0.05
# How much retrieved evidence next to a figure (co-location, capped at 1)
# adds to its similarity when candidates are ranked.
COLOCATION_WEIGHT = 0.1
# A section may place more figures than its pages alone allow (`figures_for_pages`)
# when more of them match its brief this well, up to `figure_ceiling`. Measured on
# both books of issue #264: of the candidates at 0.55 or more, 36 of 43 and 6 of 7
# fit the section (0.6: 25 of 26 and 5 of 5); the writer skips the rest.
STRONG_SIMILARITY = 0.55
# Two figures whose texts are this similar show the same thing (the same framework
# reprinted in two papers scored 0.86-0.90; different figures of one series at most
# 0.87): a section is never offered a second one, nor one the book already places.
SAME_FIGURE = 0.85


@dataclass
class Offer:
    figure: RunFigure
    score: float
    similarity: float | None = None  # to the section's brief; None without a dense index


def figures_for_pages(n_pages: float) -> int:
    """How many figures a section of `n_pages` pages may place: one per page
    and a half, at least one, at most three."""
    return max(1, min(3, round(float(n_pages or 1.0) / 1.5)))


def figure_ceiling(n_pages: float) -> int:
    """The most a section may place when that many match it strongly: one
    per half page of text, never fewer than `figures_for_pages`, at most three."""
    return max(figures_for_pages(n_pages), min(3, int(float(n_pages or 1.0) / 0.5)))


def figure_limit(n_pages: float, offers: Sequence[Offer]) -> int:
    """How many of `offers` the section may place: `figures_for_pages`, or as
    many as match strongly, up to `figure_ceiling`. A spare offer that matches
    strongly counts too: then every offer may be placed, and the writer still
    skips one that does not fit its text."""
    strong = sum(1 for o in offers if o.similarity is not None and o.similarity >= STRONG_SIMILARITY)
    return min(figure_ceiling(n_pages), max(figures_for_pages(n_pages), strong))


@dataclass
class FigureSelector:
    run: RunFigures
    chunks: Sequence[Chunk] = ()
    dense: DenseIndex | None = None
    placed: dict[str, str] = field(default_factory=dict)  # figure id -> node key
    reserved: dict[str, tuple[str, float]] = field(default_factory=dict)  # figure id -> (node key offered to, score)
    _order: list[str] = field(default_factory=list)
    # node key -> each figure's similarity (in `_order`) to that section's brief, for the sections this run writes
    _similarity: dict[str, np.ndarray] = field(default_factory=dict)
    _best: np.ndarray | None = None  # each figure's highest similarity to any of them
    _planning: "asyncio.Future[None] | None" = None
    _position: dict[str, int] = field(default_factory=dict)  # figure id -> its row in `_order`
    _queries_failed: bool = False  # a brief could not be embedded: co-location ranks from then on

    def __post_init__(self) -> None:
        self._order = [f.id for f in self.run.offerable()]
        self._position = {f: n for n, f in enumerate(self._order)}

    async def prepare_dense(self, backend: EmbeddingBackend | None, cache: VectorCache) -> None:
        """Embed the offerable figures' texts with the KB's backend (cached)."""
        if backend is None or not self._order:
            return
        texts = [self.run.figures[i].record.text for i in self._order]
        self.dense = DenseIndex(await embed_documents(backend, [texts], cache), backend)

    async def plan(self, briefs: Mapping[str, tuple[str, Callable[[str], bool] | None]]) -> None:
        """Compare every figure with the briefs of the sections this run writes
        (node key -> (brief, source scope as in `offer`); one embedding request,
        once per run, shared by concurrent callers), so each figure is offered
        where it fits best among the sections allowed to place it. A failure
        leaves each section compared on its own."""
        if self._planning is None:
            self._planning = asyncio.ensure_future(self._compare(dict(briefs)))
        try:
            await asyncio.shield(self._planning)
        except asyncio.CancelledError:
            task = asyncio.current_task()
            if task is not None and task.cancelling():
                raise  # this section is being cancelled, not the plan
            # The plan itself was cancelled: each section is compared on its own.

    async def _compare(self, briefs: dict[str, tuple[str, Callable[[str], bool] | None]]) -> None:
        if self.dense is None or not briefs:
            return
        keys = list(briefs)
        try:
            scores = await self.dense.similarities([briefs[k][0] for k in keys])
        except Exception:  # noqa: BLE001 - a refinement: each offer then compares its own section
            return
        for row, key in enumerate(keys):
            accept = briefs[key][1]
            if accept is not None:
                # A section that may not place a figure (its source scope) does not compete for it.
                outside = np.array([not accept(self.run.figures[i].record.rel_path) for i in self._order], dtype=bool)
                scores[row, outside] = -np.inf
        self._similarity = dict(zip(keys, scores))
        self._best = scores.max(axis=0)

    def mark_placed(self, figure_ids: Sequence[str], node_key: str) -> None:
        for figure_id in figure_ids:
            self.placed[figure_id] = node_key
            self.reserved.pop(figure_id, None)

    def release(self, node_key: str, *, keep: set[str] | frozenset[str] = frozenset()) -> None:
        """`node_key`'s saved text places `keep`: those become placed by it,
        and everything else it was offered or placed before is free again."""
        for figure_id in [f for f, (k, _s) in self.reserved.items() if k == node_key]:
            del self.reserved[figure_id]
        for figure_id in [f for f, k in self.placed.items() if k == node_key and f not in keep]:
            del self.placed[figure_id]
        self.mark_placed(sorted(keep), node_key)

    def _available(self, figure_id: str, node_key: str, score: float = float("inf")) -> bool:
        """Not placed, and not offered to another section that matched it at least as well."""
        if figure_id in self.placed:
            return False
        holder = self.reserved.get(figure_id)
        return holder is None or holder[0] == node_key or score > holder[1]

    def placed_elsewhere(self, node_key: str) -> set[str]:
        return {f for f, k in self.placed.items() if k != node_key}

    def _colocation(self, items: Sequence[RetrievalItem]) -> dict[str, float]:
        """figure id -> evidence weight: retrieved passages (rank r weighs
        1/(1+r)) on the figure's page or slide count fully, one page away
        half, anywhere in a source without pages a quarter."""
        index: dict[tuple[str, int | None], list[str]] = {}
        whole: dict[str, list[str]] = {}
        for figure_id in self._order:
            record = self.run.figures[figure_id].record
            if record.locator in ("page", "slide") and record.number is not None:
                index.setdefault((record.source_id, record.number), []).append(figure_id)
            else:
                whole.setdefault(record.source_id, []).append(figure_id)
        scores: dict[str, float] = {}
        for rank, item in enumerate(items):
            if item.chunk_id is None or not 0 <= item.chunk_id < len(self.chunks):
                continue
            chunk = self.chunks[item.chunk_id]
            weight = 1.0 / (1 + rank)
            number = chunk.page if chunk.page is not None else chunk.slide
            for delta, share in ((0, 1.0), (-1, 0.5), (1, 0.5)):
                if number is None:
                    break
                for figure_id in index.get((chunk.source_id, number + delta), []):
                    scores[figure_id] = scores.get(figure_id, 0.0) + share * weight
            for figure_id in whole.get(chunk.source_id, []):
                scores[figure_id] = scores.get(figure_id, 0.0) + 0.25 * weight
        return scores

    async def offer(
        self, node_key: str, items: Sequence[RetrievalItem], queries: Sequence[str], *,
        accept: Callable[[str], bool] | None, limit: int, ceiling: int | None = None,
    ) -> list[Offer]:
        """Reserve and return up to `limit` figures for `node_key`, best first,
        and further ones that match it strongly (`STRONG_SIMILARITY`) up to
        `ceiling` in all; never a figure that shows what an offered or placed
        one shows (`SAME_FIGURE`). `accept`: the section's source scope, a test
        on a source's KB-relative path (`engine.retrieval.scope.make_source_filter`);
        None for all."""
        free = [
            i for i in self._order
            if self._available(i, node_key)
            and (accept is None or accept(self.run.figures[i].record.rel_path))
        ]
        if not free or limit <= 0:
            return []
        colocation = self._colocation(items)
        similarity = await self._similarity_to(node_key, queries)
        if similarity is None:  # no dense index: co-location alone
            # Squashed below 1 (order kept) so reservations compare on the similarity scale.
            scores = {i: s / (1 + s) for i, s in colocation.items() if s >= MIN_SCORE}
        else:
            top = similarity if self._best is None else np.maximum(self._best, similarity)
            scores = {
                figure_id: float(similarity[position]) + COLOCATION_WEIGHT * min(1.0, colocation.get(figure_id, 0.0))
                for position, figure_id in enumerate(self._order)
                if similarity[position] >= DENSE_FLOOR and similarity[position] >= top[position] - BEST_MARGIN
            }
        # Sections are offered figures concurrently: availability is checked
        # again after the awaits above, right before reserving.
        ranked = sorted((s, i) for i, s in scores.items() if i in free and self._available(i, node_key, s))
        position = self._position
        # What another section was offered or placed counts as shown: drafts run concurrently.
        shown = list(self.placed) + [f for f, (k, _s) in self.reserved.items() if k != node_key]
        chosen: list[tuple[float, str]] = []
        for score, figure_id in reversed(ranked):
            sim = float(similarity[position[figure_id]]) if similarity is not None else None
            if len(chosen) >= max(limit, ceiling or 0):
                break
            if len(chosen) >= limit and (sim is None or sim < STRONG_SIMILARITY):
                continue
            if self._shows_the_same(figure_id, [f for _s, f in chosen] + shown):
                continue
            chosen.append((score, figure_id))
        for score, figure_id in chosen:
            self.reserved[figure_id] = (node_key, score)
        return [
            Offer(self.run.figures[i], round(s, 3), round(float(similarity[position[i]]), 3) if similarity is not None else None)
            for s, i in chosen
        ]

    def _shows_the_same(self, figure_id: str, others: Sequence[str]) -> bool:
        """Whether `figure_id`'s text is `SAME_FIGURE`-close to any of `others` (dense index only)."""
        if self.dense is None or not others:
            return False
        rows = [self._position[f] for f in others if f in self._position and f != figure_id]
        if not rows or figure_id not in self._position:
            return False
        matrix = self.dense.matrix
        return bool((matrix[rows] @ matrix[self._position[figure_id]] >= SAME_FIGURE).any())

    async def _similarity_to(self, node_key: str, queries: Sequence[str]) -> np.ndarray | None:
        """Each figure's similarity to the section's brief (`queries[0]`), from
        the plan or computed now; None without a dense index."""
        if node_key in self._similarity:
            return self._similarity[node_key]
        if self.dense is None or self._queries_failed or not queries:
            return None
        try:
            return (await self.dense.similarities([queries[0]]))[0]
        except Exception:  # noqa: BLE001 - dense scoring is a refinement; co-location still answers
            self._queries_failed = True  # the figures' own vectors still tell twins apart
            return None


TABLE_PREVIEW = 1500  # characters of a table's cells shown to the writer


def _indent(text: str) -> str:
    return "\n".join("    " + line for line in text.splitlines())


def describe_offers(offers: Sequence[Offer]) -> str:
    """The writer prompt's figure block."""
    if not offers:
        return "(none)"
    blocks = []
    for offer in offers:
        record = offer.figure.record
        kind = f"table, printed as a table of {len(record.table)} rows" if offer.figure.is_table else (record.kind or "figure")
        lines = [f"[fig:{record.id}] kind={kind} source=\"{offer.figure.source_path.name}\" loc=\"{record.loc or 'whole file'}\""]
        caption = " ".join(p for p in (record.label, record.caption) if p)
        if caption:
            lines.append(f"  Original caption: {caption}")
        if record.description:
            lines.append(f"  Shows: {record.description}")
        elif record.context:
            lines.append(f"  The source says: {record.context}")
        if offer.figure.is_table:
            cells = table_markdown(record.table, escape=False)
            lines.append("  Its cells (the book prints them exactly so; do not copy them into your text):\n" + _indent(cells[:TABLE_PREVIEW] + ("\n..." if len(cells) > TABLE_PREVIEW else "")))
        blocks.append("\n".join(lines))
    return "\n".join(blocks)
