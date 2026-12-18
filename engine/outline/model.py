"""The outline draft: a plain nested tree, independent of any run or database."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterator

# Hard cap on one draft: an import or proposal larger than this is cut (with
# the `truncated` warning) rather than flooding the outline.
MAX_NODES = 1000
MAX_TITLE_CHARS = 300


@dataclass
class DraftNode:
    """One outline node. `n_pages` is None when the source gave no page
    budget; `budget.distribute` fills those in."""

    title: str
    summary: str = ""
    n_pages: float | None = None
    children: list["DraftNode"] = field(default_factory=list)

    def to_json(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "summary": self.summary,
            "n_pages": self.n_pages,
            "children": [child.to_json() for child in self.children],
        }

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> "DraftNode":
        pages = data.get("n_pages")
        return cls(
            title=str(data.get("title") or "").strip(),
            summary=str(data.get("summary") or "").strip(),
            n_pages=float(pages) if pages is not None else None,
            children=[cls.from_json(child) for child in data.get("children") or [] if isinstance(child, dict)],
        )


def walk(nodes: list[DraftNode]) -> Iterator[DraftNode]:
    """Pre-order over a forest."""
    for node in nodes:
        yield node
        yield from walk(node.children)


def count(nodes: list[DraftNode]) -> int:
    return sum(1 for _ in walk(nodes))


def depth(nodes: list[DraftNode]) -> int:
    return max((1 + depth(node.children) for node in nodes), default=0)


def leaf_count(node: DraftNode) -> int:
    return sum(leaf_count(child) for child in node.children) if node.children else 1
