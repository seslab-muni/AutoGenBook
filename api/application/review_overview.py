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

from api.domain.models import NodeComment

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
class ReviewOverview:
    sections: list[SectionOverview]
    types: list[IssueTypeCount]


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


def build_overview(open_reviews: Sequence[NodeComment]) -> ReviewOverview:
    """`open_reviews`: the open/orphaned review roots of one project."""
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
    return ReviewOverview(sections=sections, types=types)
