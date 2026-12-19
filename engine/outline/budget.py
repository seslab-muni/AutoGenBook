"""Page budgets of an outline draft (issue #185).

`distribute` fills in the budgets a draft does not state and never changes
one that is stated; `fit` rescales every budget so the top level adds up to
the book's total and every node's children add up to the node. Both work in
tenths of a page (the unit the engine plans in) and keep sums exact.
"""

from __future__ import annotations

import copy

from engine.outline.model import DraftNode, leaf_count

UNIT = 10  # tenths of a page
MIN_PAGES = 0.1
# A node without a stated budget never gets less than this per leaf below it.
FLOOR_PER_LEAF = 0.5


def scale(values: list[float], total: float, *, minimum: float = MIN_PAGES) -> list[float]:
    """`values` scaled proportionally to add up to `total` exactly, rounded
    to tenths by largest remainder, none below `minimum` (the shortfall is
    taken from the largest shares; if `total` cannot cover `minimum` for
    every value, all get `minimum`)."""
    n = len(values)
    if n == 0:
        return []
    weights = [max(0.0, float(v)) for v in values]
    if sum(weights) <= 0:
        weights = [1.0] * n
    target = round(total * UNIT)
    floor = round(minimum * UNIT)
    if target < floor * n:
        return [minimum] * n
    weight_sum = sum(weights)
    raw = [w / weight_sum * target for w in weights]
    parts = [int(r) for r in raw]
    for i in sorted(range(n), key=lambda i: raw[i] - parts[i], reverse=True)[: target - sum(parts)]:
        parts[i] += 1
    for i in range(n):
        while parts[i] < floor:
            donor = max(range(n), key=lambda j: parts[j])
            parts[donor] -= 1
            parts[i] += 1
    return [p / UNIT for p in parts]


def _roll_up(nodes: list[DraftNode]) -> None:
    """A node without a budget whose children all have one gets their sum."""
    for node in nodes:
        _roll_up(node.children)
        if node.n_pages is None and node.children and all(c.n_pages is not None for c in node.children):
            node.n_pages = round(sum(c.n_pages or 0.0 for c in node.children), 1)


def _fill(siblings: list[DraftNode], budget: float | None) -> None:
    missing = [node for node in siblings if node.n_pages is None]
    if missing:
        weights = [float(leaf_count(node)) for node in missing]
        if budget is None:
            shares = weights
        else:
            given = [node for node in siblings if node.n_pages is not None]
            stated = sum(node.n_pages or 0.0 for node in given)
            if budget - stated >= FLOOR_PER_LEAF * sum(weights) or not given:
                shares = scale(weights, max(budget - stated, FLOOR_PER_LEAF * sum(weights)))
            else:
                # The stated siblings already use up the budget (a merge that
                # kept removed sections): nothing is rewritten, the new nodes
                # get the stated siblings' average per leaf, and the overrun
                # stays visible for an explicit fit (as in `place_new_node`).
                per_leaf = stated / sum(leaf_count(node) for node in given)
                shares = [max(FLOOR_PER_LEAF * w, round(per_leaf * w, 1)) for w in weights]
        for node, share in zip(missing, shares):
            node.n_pages = share
    for node in siblings:
        if node.children:
            _fill(node.children, node.n_pages)


def distribute(nodes: list[DraftNode], total: float | None) -> list[DraftNode]:
    """A copy of `nodes` with every missing `n_pages` filled: siblings share
    what their parent's budget (the book's `total` at the top) leaves after
    the stated budgets, in proportion to how many leaves each has. Without a
    `total`, a leaf gets one page and a parent the sum of its children."""
    result = copy.deepcopy(nodes)
    _roll_up(result)
    _fill(result, total)
    return result


def fit(nodes: list[DraftNode], total: float) -> list[DraftNode]:
    """A copy of `nodes` with every budget rescaled: the top level adds up
    to `total` and each node's children to the node, keeping proportions
    (a node without a budget weighs as many pages as it has leaves)."""
    result = copy.deepcopy(nodes)

    def apply(siblings: list[DraftNode], budget: float) -> None:
        weights = [node.n_pages if node.n_pages is not None else float(leaf_count(node)) for node in siblings]
        for node, pages in zip(siblings, scale(weights, budget)):
            node.n_pages = pages
            if node.children:
                apply(node.children, pages)

    apply(result, total)
    return result


def top_total(nodes: list[DraftNode]) -> float:
    return round(sum(node.n_pages or 0.0 for node in nodes), 1)


def place_new_node(parent_pages: float | None, sibling_pages: list[float]) -> tuple[float, list[float] | None]:
    """Budget for one node added to a sibling group, and the siblings' new
    budgets when they have to make room (None: they keep theirs).

    The new node takes what the parent's budget (the book's total at the top)
    leaves after its siblings. When nothing is left and the siblings add up
    to the parent, it takes an equal share and the siblings shrink in
    proportion, so the outline keeps adding up. When they did not add up to
    begin with (an outline from before budgets were kept), nothing is
    rewritten: it gets the siblings' average, and the mismatch stays visible
    for an explicit fit."""
    stated = sum(sibling_pages)
    if parent_pages is None:
        return (round(stated / len(sibling_pages), 1) if sibling_pages else 1.0), None
    left = round(parent_pages - stated, 1)
    if left >= MIN_PAGES:
        return left, None
    if sibling_pages and abs(left) < 0.5:
        share = max(MIN_PAGES, round(parent_pages / (len(sibling_pages) + 1), 1))
        return share, scale(sibling_pages, parent_pages - share)
    if sibling_pages:
        return max(MIN_PAGES, round(stated / len(sibling_pages), 1)), None
    return max(MIN_PAGES, round(parent_pages, 1)), None
