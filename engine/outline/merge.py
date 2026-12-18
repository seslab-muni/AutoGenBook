"""Diff an incoming outline draft against an existing outline (issue #185).

`merge(incoming, existing)` matches every incoming node to at most one
existing node and returns one tree that shows both:

- `added`: no existing counterpart;
- `matched`: an existing node (`id`) continues as this incoming node, with
  `renamed_from` when its title changed and `moved` when its parent did;
- `removed`: an existing node nothing matched, placed where it was (under
  its old parent's counterpart, after its old previous sibling) so a client
  can keep it simply by flipping it back into the tree.

Matching is by normalised title (case, diacritics, numbering and keyword
prefixes ignored): exact matches first, preferring the same parent and then
the nearest position, then close titles (`difflib` ratio) under the same
parent, then very close titles anywhere. Deterministic for a given input.
"""

from __future__ import annotations

import difflib
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Iterator, Literal

from engine.outline.model import DraftNode
from engine.outline.parse import clean_title

State = Literal["added", "matched", "removed"]

SAME_PARENT_RATIO = 0.8
COMPARISON_BUDGET = 200_000
ANYWHERE_RATIO = 0.92


@dataclass(frozen=True)
class ExistingNode:
    """One live node of the current outline, flat."""

    id: str
    parent_id: str | None
    order_index: int
    title: str
    summary: str = ""
    n_pages: float | None = None


@dataclass
class MergedNode:
    title: str
    summary: str
    n_pages: float | None
    state: State
    id: str | None = None
    renamed_from: str | None = None
    moved: bool = False
    children: list["MergedNode"] = field(default_factory=list)

    def to_json(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "summary": self.summary,
            "n_pages": self.n_pages,
            "state": self.state,
            "renamed_from": self.renamed_from,
            "moved": self.moved,
            "children": [child.to_json() for child in self.children],
        }


def normalize(title: str) -> str:
    cleaned, _ = clean_title(title)
    decomposed = unicodedata.normalize("NFKD", cleaned.casefold())
    without_marks = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return " ".join(re.sub(r"[^\w]+", " ", without_marks).split())


@dataclass
class _Incoming:
    node: DraftNode
    parent: "_Incoming | None"
    position: int
    key: str
    match: ExistingNode | None = None


def merge(incoming: list[DraftNode], existing: list[ExistingNode]) -> list[MergedNode]:
    """The merged tree of `incoming` over `existing` (see the module doc).
    Existing nodes whose parent is not in `existing` are its top level, so a
    subtree (a branch proposal) merges the same way as a whole outline."""
    ids = {node.id for node in existing}
    by_parent: dict[str | None, list[ExistingNode]] = {}
    for node in existing:
        by_parent.setdefault(node.parent_id if node.parent_id in ids else None, []).append(node)
    for siblings in by_parent.values():
        siblings.sort(key=lambda n: n.order_index)
    parent_of = {node.id: (node.parent_id if node.parent_id in ids else None) for node in existing}
    position_of = {node.id: index for siblings in by_parent.values() for index, node in enumerate(siblings)}
    keys = {node.id: normalize(node.title) for node in existing}

    flat: list[_Incoming] = []

    def collect(nodes: list[DraftNode], parent: _Incoming | None) -> None:
        for position, node in enumerate(nodes):
            entry = _Incoming(node, parent, position, normalize(node.title))
            flat.append(entry)
            collect(node.children, entry)

    collect(incoming, None)
    used: set[str] = set()

    def expected_parent(entry: _Incoming) -> str | None:
        return entry.parent.match.id if entry.parent and entry.parent.match else None

    def pick(entry: _Incoming, candidates: list[ExistingNode]) -> ExistingNode | None:
        if not candidates:
            return None
        parent = expected_parent(entry)
        return min(
            candidates,
            key=lambda c: (parent_of[c.id] != parent, abs(position_of[c.id] - entry.position), position_of[c.id]),
        )

    for entry in flat:  # exact titles, pre-order so parents match first
        if entry.key:
            entry.match = pick(entry, [n for n in existing if n.id not in used and keys[n.id] == entry.key])
            if entry.match:
                used.add(entry.match.id)

    def similar(key: str, candidates: list[ExistingNode], threshold: float) -> list[tuple[float, ExistingNode]]:
        """Candidates at least `threshold` similar to `key` (difflib), cheap
        upper bounds first; `key` is the cached side of the matcher."""
        matcher = difflib.SequenceMatcher(None, autojunk=False)
        matcher.set_seq2(key)
        out: list[tuple[float, ExistingNode]] = []
        for candidate in candidates:
            budget[0] -= 1
            matcher.set_seq1(keys[candidate.id])
            if matcher.real_quick_ratio() >= threshold and matcher.quick_ratio() >= threshold:
                score = matcher.ratio()
                if score >= threshold:
                    out.append((score, candidate))
        return out

    def extends(a: str, b: str) -> bool:
        """One title is the other plus words ("Sampling" / "Sampling theorem")."""
        short, long = sorted((a, b), key=len)
        return len(short) >= 6 and f" {short} " in f" {long} "

    # Title comparisons the close-title pass may spend: a nicety for real
    # outlines, never worth seconds of CPU on a pathological one.
    budget = [COMPARISON_BUDGET]
    for entry in flat:  # close titles: same parent first, then anywhere
        if entry.match or not entry.key:
            continue
        parent = expected_parent(entry)
        free = [n for n in existing if n.id not in used and keys[n.id]]
        if budget[0] <= 0:
            break
        siblings = [n for n in free if parent_of[n.id] == parent]
        scored = [(1.0, n) for n in siblings if extends(keys[n.id], entry.key)]
        scored += similar(entry.key, siblings, SAME_PARENT_RATIO)
        if not scored:
            scored = similar(entry.key, free, ANYWHERE_RATIO)
        if scored:
            entry.match = max(scored, key=lambda pair: (pair[0], -abs(position_of[pair[1].id] - entry.position)))[1]
            used.add(entry.match.id)

    merged_of_existing: dict[str, MergedNode] = {}

    def build(nodes: list[DraftNode], entries: Iterator[_Incoming]) -> list[MergedNode]:
        out: list[MergedNode] = []
        for node in nodes:
            entry = next(entries)
            match = entry.match
            if match is None:
                merged = MergedNode(title=node.title, summary=node.summary, n_pages=node.n_pages, state="added")
            else:
                merged = MergedNode(
                    title=node.title,
                    summary=node.summary or match.summary,
                    n_pages=node.n_pages if node.n_pages is not None else match.n_pages,
                    state="matched",
                    id=match.id,
                    renamed_from=match.title if match.title.strip() != node.title.strip() else None,
                    moved=parent_of[match.id] != expected_parent(entry),
                )
                merged_of_existing[match.id] = merged
            merged.children = build(node.children, entries)
            out.append(merged)
        return out

    roots = build(incoming, iter(flat))

    def place_removed(parent_id: str | None) -> None:
        siblings = by_parent.get(parent_id, [])
        for index, node in enumerate(siblings):
            if node.id not in used:
                removed = MergedNode(
                    title=node.title, summary=node.summary, n_pages=node.n_pages, state="removed", id=node.id
                )
                merged_of_existing[node.id] = removed
                target = roots if parent_id is None else merged_of_existing[parent_id].children
                positions = {id(item): at for at, item in enumerate(target)}
                anchor = next(
                    (positions[id(merged_of_existing[prev.id])] for prev in reversed(siblings[:index]) if id(merged_of_existing[prev.id]) in positions),
                    None,
                )
                target.insert(anchor + 1 if anchor is not None else 0, removed)
            place_removed(node.id)

    place_removed(None)
    return roots
