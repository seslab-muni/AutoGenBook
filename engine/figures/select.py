"""Which figures a section's writer is offered.

A figure is a candidate for a section when it sits next to the evidence the
section retrieved (same source, same or adjacent page/slide: language-free,
and the strongest signal for a Czech book written from English sources) and,
when the KB has a dense index, when its text is close to the section's query
in embedding space. Figures with neither caption, description nor context are
never offered: the writer must know what it places.

Sections are drafted concurrently, so offers go through one reservation
book: a figure offered to one section is offered to another only when it
matches that one better (two drafts may then both place it; the book prints
it once, at the first placement, and the other's references still point to
it); once a draft is saved, what it did not place is free again and what it
placed is never offered again. The asyncio event loop is single-threaded, so
no lock is needed.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Sequence

import numpy as np

from engine.figures.kb import RunFigure, RunFigures
from engine.retrieval.dense import DenseIndex, EmbeddingBackend, VectorCache, embed_documents
from engine.retrieval.types import Chunk, RetrievalItem

MIN_SCORE = 0.3
# A figure's text counts towards a section by its cosine similarity to the
# section's query above this floor. Measured on a Czech book written from
# English sources (qwen3-embedding-4b): the right figure scored 0.57 and 0.72,
# the best wrong one 0.45 - so similarity alone offers a figure from 0.55.
DENSE_FLOOR = 0.25


@dataclass
class Offer:
    figure: RunFigure
    score: float


def figures_for_pages(n_pages: float) -> int:
    """How many figures a section of `n_pages` pages may place: one per page
    and a half, at least one, at most three."""
    return max(1, min(3, round(float(n_pages or 1.0) / 1.5)))


@dataclass
class FigureSelector:
    run: RunFigures
    chunks: Sequence[Chunk] = ()
    dense: DenseIndex | None = None
    placed: dict[str, str] = field(default_factory=dict)  # figure id -> node key
    reserved: dict[str, tuple[str, float]] = field(default_factory=dict)  # figure id -> (node key offered to, score)
    _order: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        self._order = [f.id for f in self.run.offerable()]

    async def prepare_dense(self, backend: EmbeddingBackend | None, cache: VectorCache) -> None:
        """Embed the offerable figures' texts with the KB's backend (cached)."""
        if backend is None or not self._order:
            return
        texts = [self.run.figures[i].record.text for i in self._order]
        self.dense = DenseIndex(await embed_documents(backend, [texts], cache), backend)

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
        accept: Callable[[str], bool] | None, limit: int,
    ) -> list[Offer]:
        """Reserve and return up to `limit` figures for `node_key`, best first.
        `accept`: the section's source scope, a test on a source's KB-relative
        path (`engine.retrieval.scope.make_source_filter`); None for all."""
        free = [
            i for i in self._order
            if self._available(i, node_key)
            and (accept is None or accept(self.run.figures[i].record.rel_path))
        ]
        if not free or limit <= 0:
            return []
        scores = self._colocation(items)
        if self.dense is not None and queries:
            mask = np.array([i in free for i in self._order], dtype=bool)
            try:
                for position, similarity in await self.dense.search(queries[0], top=20, mask=mask):
                    figure_id = self._order[position]
                    scores[figure_id] = scores.get(figure_id, 0.0) + max(0.0, similarity - DENSE_FLOOR)
            except Exception:  # noqa: BLE001 - dense scoring is a refinement; co-location still answers
                self.dense = None
        # Sections are offered figures concurrently: availability is checked
        # again after the awaits above, right before reserving.
        ranked = sorted((s, i) for i, s in scores.items() if i in free and s >= MIN_SCORE and self._available(i, node_key, s))
        chosen = [Offer(self.run.figures[i], round(s, 3)) for s, i in reversed(ranked)][:limit]
        for offer in chosen:
            self.reserved[offer.figure.id] = (node_key, offer.score)
        return chosen


def describe_offers(offers: Sequence[Offer]) -> str:
    """The writer prompt's figure block."""
    if not offers:
        return "(none)"
    blocks = []
    for offer in offers:
        record = offer.figure.record
        lines = [f"[fig:{record.id}] kind={record.kind or 'figure'} source=\"{offer.figure.source_path.name}\" loc=\"{record.loc or 'whole file'}\""]
        caption = " ".join(p for p in (record.label, record.caption) if p)
        if caption:
            lines.append(f"  Original caption: {caption}")
        if record.description:
            lines.append(f"  Shows: {record.description}")
        elif record.context:
            lines.append(f"  The source says: {record.context}")
        blocks.append("\n".join(lines))
    return "\n".join(blocks)
