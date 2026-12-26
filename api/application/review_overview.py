"""The book-wide review overview (issue #310): per section its first open
issue, and the open issues of the whole project by type.

The per-node counts by severity are on the outline (`OutlineNode.
open_major_issue_count` / `open_minor_issue_count`, one grouped query), and
the tree, pages and "reviewed" state are the outline's too; this module adds
only what the outline does not carry, read from the open `kind=review` rows
(`api.application.review_import`), so it stays small on a long book: one short
entry per section with open issues, one per issue type.
"""
from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass

import re

from api.domain.models import NodeComment, OutlineNode
from engine.pipeline.support import _segments

# Long enough for one table row (the client ellipsizes it), short enough that
# the whole overview of a 100-page book stays a few kB.
MAX_DESCRIPTION = 280


@dataclass(frozen=True)
class OpenIssue:
    comment_id: uuid.UUID
    type: str
    severity: str
    description: str


@dataclass(frozen=True)
class SectionOverview:
    node_id: uuid.UUID
    first_issue: OpenIssue


@dataclass(frozen=True)
class IssueTypeCount:
    type: str
    major: int
    minor: int


@dataclass(frozen=True)
class CitationCounts:
    """Issue #386 (A3b): the book's citations by the status a chip shows (`checked` = auto-check
    passed, `partial` = found partial support, `flagged`, `unchecked`) and its open unsupported
    claims (sentences left without a source)."""

    checked: int = 0
    partial: int = 0
    flagged: int = 0
    unchecked: int = 0
    unsupported_claims: int = 0


@dataclass(frozen=True)
class ReviewOverview:
    sections: list[SectionOverview]
    types: list[IssueTypeCount]
    citations: CitationCounts = CitationCounts()


def _severity(row: NodeComment) -> str:
    # The import folds every severity into these two, minor by default.
    return "major" if row.payload.get("severity") == "major" else "minor"


def _type(row: NodeComment) -> str:
    value = row.payload.get("type")
    return value.strip() if isinstance(value, str) and value.strip() else "other"


def type_group(issue_type: str) -> str:
    """The family an issue type counts under: `consistency:term` and
    `Consistency` are both `consistency`."""
    return issue_type.split(":", 1)[0].strip().lower() or "other"


def _short(text: str) -> str:
    text = " ".join(text.split())
    return text if len(text) <= MAX_DESCRIPTION else text[: MAX_DESCRIPTION - 1].rstrip() + "…"


def _reading_order(row: NodeComment) -> tuple[int, int, str, str]:
    """Majors first; within a severity the margin's order: whole-section and
    orphaned issues, then by where the quote sits, then oldest first."""
    start = (row.anchor or {}).get("start")
    position = start if isinstance(start, int) and row.anchor is not None else -1
    return (0 if _severity(row) == "major" else 1, position, row.created_at.isoformat(), str(row.id))


# A citation marker as the editor reads it (`app/src/features/editor/lib/citation-keys.ts`): keys
# with a known prefix in square brackets, not glued to a word, not a link.
_KEY = r"[A-Za-z0-9_.:\-]+"
_MARKER_RE = re.compile(rf"(?<![!\w\]\\])\[({_KEY}(?:\s*[,;]\s*{_KEY})*)\](?![(\[])")
_PREFIXES = ("kb_", "web_", "RID:", "ref_", "doi:", "rw_")
_VERDICT_STATUS = {"supported": "checked", "partial": "partial", "unsupported": "flagged"}


def _clusters(block: str) -> list[tuple[int, list[str]]]:
    """`(offset, keys)` of each citation cluster of `block`: adjacent markers (only whitespace
    between them) are one cluster, as the editor shows one chip."""
    out: list[tuple[int, list[str]]] = []
    last_end = -1
    for match in _MARKER_RE.finditer(block):
        keys = [k.strip() for k in re.split(r"[,;]", match.group(1)) if k.strip()]
        if not keys or not all(k.startswith(_PREFIXES) for k in keys):
            continue
        if out and last_end >= 0 and not block[last_end:match.start()].strip():
            out[-1][1].extend(k for k in keys if k not in out[-1][1])
        else:
            out.append((match.start(), keys))
        last_end = match.end()
    return out


def _cluster_status(statuses: list[str]) -> str:
    """As the editor's chip (`citation-evidence.ts:clusterStatus`)."""
    if "flagged" in statuses:
        return "flagged"
    if not statuses or "unchecked" in statuses:
        return "unchecked"
    return "checked" if "checked" in statuses else "partial"


def citation_counts(nodes: Sequence[OutlineNode], open_reviews: Sequence[NodeComment]) -> CitationCounts:
    """The book's citations by status, as the chips show them: a stored verdict counts only while
    the paragraph it judged stands unchanged in the section's current text (the engine's blocks,
    `engine.pipeline.support._segments`), like the editor's `citationStatuses`."""
    counts = {"checked": 0, "partial": 0, "flagged": 0, "unchecked": 0}
    parents = {n.parent_id for n in nodes if n.parent_id is not None}
    for node in nodes:
        content = node.content_markdown or ""
        if node.id in parents or "[" not in content:
            continue
        judged: dict[tuple[str, int], dict[str, str]] = {}
        for entry in node.rag_citations or []:
            if not isinstance(entry, dict) or not isinstance(entry.get("id"), str):
                continue
            for check in entry.get("checks") or []:
                if isinstance(check, dict) and isinstance(check.get("span"), str) and isinstance(check.get("at"), int):
                    status = _VERDICT_STATUS.get(check.get("verdict"), "unchecked")
                    judged.setdefault((check["span"], check["at"]), {})[entry["id"]] = status
        for start, end, _prose in _segments(content):
            block = content[start:end]
            for at, keys in _clusters(block):
                known = judged.get((block, at), {})
                counts[_cluster_status([known.get(k, "unchecked") for k in keys])] += 1
    claims = sum(1 for row in open_reviews if _type(row).lower() == "unsupported_claim")
    return CitationCounts(**counts, unsupported_claims=claims)


def build_overview(
    open_reviews: Sequence[NodeComment], nodes: Sequence[OutlineNode] = (),
) -> ReviewOverview:
    """`open_reviews`: the open/orphaned review roots of one project; `nodes` its outline (for the
    citation counts)."""
    by_node: dict[uuid.UUID, list[NodeComment]] = {}
    by_type: dict[str, list[int]] = {}
    for row in open_reviews:
        by_node.setdefault(row.node_id, []).append(row)
        counts = by_type.setdefault(type_group(_type(row)), [0, 0])
        counts[0 if _severity(row) == "major" else 1] += 1
    sections = []
    for node_id, rows in by_node.items():
        first = min(rows, key=_reading_order)
        sections.append(
            SectionOverview(
                node_id=node_id,
                first_issue=OpenIssue(
                    comment_id=first.id,
                    type=_type(first),
                    severity=_severity(first),
                    description=_short(first.body_markdown),
                ),
            )
        )
    types = [IssueTypeCount(type=name, major=major, minor=minor) for name, (major, minor) in by_type.items()]
    types.sort(key=lambda t: (-(t.major + t.minor), -t.major, t.type))
    return ReviewOverview(sections=sections, types=types, citations=citation_counts(nodes, open_reviews))
