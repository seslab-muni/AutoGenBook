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

from api.domain.models import NodeCitationText, NodeComment
from engine.assemble.citations import find_citations, merge_adjacent
from engine.pipeline.support import segments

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


_VERDICT_STATUS = {"supported": "checked", "partial": "partial", "unsupported": "flagged"}


def _cluster_status(statuses: list[str]) -> str:
    """As the editor's chip (`citation-evidence.ts:clusterStatus`)."""
    if "flagged" in statuses:
        return "flagged"
    if not statuses or "unchecked" in statuses:
        return "unchecked"
    return "checked" if "checked" in statuses else "partial"


def citation_counts(nodes: Sequence[NodeCitationText], open_reviews: Sequence[NodeComment]) -> CitationCounts:
    """The book's citations by status, as the chips show them: a stored verdict counts only while
    the paragraph it judged stands unchanged in the section's current text (the engine's blocks,
    `engine.pipeline.support.segments`), clusters read with the engine's `find_citations` and
    `merge_adjacent`, like the editor's `citationStatuses`."""
    counts = {"checked": 0, "partial": 0, "flagged": 0, "unchecked": 0}
    parents = {n.parent_id for n in nodes if n.parent_id is not None}
    for node in nodes:
        content = node.content_markdown or ""
        if node.id in parents or not content.strip():
            continue
        judged: dict[tuple[str, int], dict[str, str]] = {}
        for entry in node.rag_citations or []:
            if not isinstance(entry, dict) or not isinstance(entry.get("id"), str):
                continue
            for check in entry.get("checks") or []:
                if not isinstance(check, dict):
                    continue
                at = check.get("at")
                if isinstance(check.get("span"), str) and isinstance(at, int) and not isinstance(at, bool):
                    status = _VERDICT_STATUS.get(check.get("verdict"), "unchecked")
                    judged.setdefault((check["span"], check["at"]), {})[entry["id"]] = status
        # The clusters as the engine and the editor read them (code skipped, adjacent markers
        # merged), each in the engine block it starts in.
        blocks = segments(content)
        for match in merge_adjacent(content, find_citations(content)):
            block = next(((a, b) for a, b, prose in blocks if prose and a <= match.start < b), None)
            known = judged.get((content[block[0]:block[1]], match.start - block[0]), {}) if block else {}
            counts[_cluster_status([known.get(k, "unchecked") for k in match.keys])] += 1
    claims = sum(1 for row in open_reviews if _type(row).lower() == "unsupported_claim")
    return CitationCounts(**counts, unsupported_claims=claims)


def build_overview(
    open_reviews: Sequence[NodeComment], nodes: Sequence[NodeCitationText] = (),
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
