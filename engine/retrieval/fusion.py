"""Reciprocal rank fusion and source diversification."""

from __future__ import annotations

from typing import Callable, Hashable, Sequence, TypeVar

T = TypeVar("T", bound=Hashable)


def rrf(
    rankings: Sequence[Sequence[T]], *, k: int = 60, weights: Sequence[float] | None = None
) -> list[tuple[T, float]]:
    """Fuse ranked lists: score(d) = sum w / (k + rank), each list's weight `w`
    1 unless `weights` says otherwise. Ties keep first-seen order."""
    scores: dict[T, float] = {}
    order: dict[T, int] = {}
    for index, ranking in enumerate(rankings):
        weight = 1.0 if weights is None else float(weights[index])
        for rank, doc in enumerate(ranking, start=1):
            scores[doc] = scores.get(doc, 0.0) + weight / (k + rank)
            order.setdefault(doc, len(order))
    return sorted(scores.items(), key=lambda kv: (-kv[1], order[kv[0]]))


def diversify(items: Sequence[T], key: Callable[[T], str], k: int) -> list[T]:
    """One item per source first (in rank order), then fill up to `k`."""
    if k <= 0:
        return []
    chosen: list[T] = []
    seen: set[str] = set()
    for item in items:
        source = key(item)
        if source in seen:
            continue
        chosen.append(item)
        seen.add(source)
        if len(chosen) >= k:
            return chosen
    for item in items:
        if item not in chosen:
            chosen.append(item)
            if len(chosen) >= k:
                break
    return chosen
