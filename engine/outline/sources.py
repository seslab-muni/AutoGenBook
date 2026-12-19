"""What the sources cover, compactly, for an outline planner (issue #185):
each source's own table of contents, read from the heading paths its chunks
carry, so a proposal follows what the material can actually support."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from engine.assemble.markdown import strip_writing_instructions
from engine.outline.model import DraftNode

MAX_HEADINGS_PER_SOURCE = 40


def sources_map(chunks: Sequence[Any], max_chars: int = 8000) -> str:
    """One block per source document: its name, how many passages it has,
    and its first two heading levels in reading order (`chunk.heading_path`
    is `[document, h1, h2, ...]`). Cut to `max_chars`; "(no sources)" for none."""
    docs: dict[int, dict[str, Any]] = {}
    for chunk in chunks:
        entry = docs.setdefault(chunk.doc, {"name": chunk.heading_path[0] if chunk.heading_path else chunk.rel_path, "count": 0, "headings": []})
        entry["count"] += 1
        path = tuple(title.strip() for title in chunk.heading_path[1:3] if title.strip())
        for depth in range(1, len(path) + 1):
            heading = path[:depth]
            if heading not in entry["headings"] and len(entry["headings"]) < MAX_HEADINGS_PER_SOURCE:
                entry["headings"].append(heading)
    if not docs:
        return "(no sources)"
    blocks: list[str] = []
    for index in sorted(docs):
        entry = docs[index]
        lines = [f"Source: {entry['name']} ({entry['count']} passages)"]
        lines += [f"{'  ' * len(heading)}- {heading[-1]}" for heading in entry["headings"]]
        blocks.append("\n".join(lines))
    text = "\n\n".join(blocks)
    return text if len(text) <= max_chars else text[: max_chars - 3].rstrip() + "..."


def draft_from_graph(graph: Any) -> list[DraftNode]:
    """A document graph's outline as a draft (no root, briefs without the
    API's "Writing instructions:" trailer) - what a plan run hands back."""

    def build(key: str) -> list[DraftNode]:
        nodes: list[DraftNode] = []
        for child in graph.children.get(key, []):
            attrs = graph.nodes[child]
            pages = attrs.get("n_pages")
            nodes.append(
                DraftNode(
                    title=str(attrs.get("title", "")).strip(),
                    summary=strip_writing_instructions(str(attrs.get("summary", ""))),
                    n_pages=float(pages) if pages is not None else None,
                    children=build(child),
                )
            )
        return nodes

    from engine.graph.keys import ROOT

    return build(ROOT)
