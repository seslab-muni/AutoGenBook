"""Which figures a section's writer is offered.

A figure is a candidate for a section when it sits next to the evidence the
section retrieved (same source, same or adjacent page/slide: language-free,
and the strongest signal for a Czech book written from English sources) and,
when the KB has a dense index, when its text is close to the section's query
in embedding space. Figures with neither caption, description nor context are
never offered: the writer must know what it places.

Sections are written concurrently, so offers go through one reservation
book: a figure offered to one section is not offered to another until that
section is finished and did not use it; a placed figure is never offered
again. The asyncio event loop is single-threaded, so no lock is needed.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Sequence

import numpy as np

from engine.figures.kb import RunFigure, RunFigures
from engine.retrieval.dense import DenseIndex, EmbeddingBackend, VectorCache, embed_documents
from engine.retrieval.types import Chunk, RetrievalItem

MIN_SCORE = 0.3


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
    reserved: dict[str, str] = field(default_factory=dict)  # figure id -> node key it is offered to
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
        """Give back what `node_key` was offered; ids in `keep` become placed
        by it instead (its saved text uses them)."""
        for figure_id in [f for f, k in self.reserved.items() if k == node_key]:
            del self.reserved[figure_id]
        self.mark_placed(sorted(keep), node_key)

    def _available(self, figure_id: str, node_key: str) -> bool:
        return figure_id not in self.placed and self.reserved.get(figure_id, node_key) == node_key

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
                    scores[figure_id] = scores.get(figure_id, 0.0) + max(0.0, similarity - 0.3)
            except Exception:  # noqa: BLE001 - dense scoring is a refinement; co-location still answers
                self.dense = None
        # Sections are offered figures concurrently: availability is checked
        # again after the awaits above, right before reserving.
        ranked = sorted((s, i) for i, s in scores.items() if i in free and s >= MIN_SCORE and self._available(i, node_key))
        chosen = [Offer(self.run.figures[i], round(s, 3)) for s, i in reversed(ranked)][:limit]
        for offer in chosen:
            self.reserved[offer.figure.id] = node_key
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
