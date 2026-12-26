"""Reviewer issues as `kind=review` margin cards (issue #182, phase 3).

`graph_import` hands this module a section's review as the engine wrote it
(`out/section_reviews/<key>_revised.json`, else `<key>.json`)::

    {"ok_to_keep": bool,
     "issues": [{"type", "severity", "description", "required_fix",
                 "quote"?, "start"?, "end"?, "replace_from"?, "replace_to"?}],
     "suggested_edits": [str], "retrieval_queries": [str]}

and the section text it imported into `content_markdown`.

**One `review` row per issue** - author NULL, `thread_id = id`,
`body_markdown` = the description, status `open` (`orphaned` when the quote
cannot be found in the imported text), `anchor` = the issue's quote resolved
against the imported text (`null` for a whole-section issue). `payload`::

    issueKey     stable identity: sha256(type, quote, description)[:32]
    type         the reviewer's issue type ("coverage", "consistency:term", ...)
    severity     "major" | "minor" (critical and its aliases fold into major;
                 the engine's alias table, `engine.agents.models`)
    requiredFix  what to change
    replaceFrom / replaceTo   optional literal replacement ("" when none)
    quote        the quoted text as the engine matched it ("" = whole section)
    okToKeep     the section review's own verdict (same on every issue)
    source       "reviewer" (the LLM reviewer), "consistency" (the cross-
                 section consistency pass; type "consistency:*"),
                 "citation" (the engine's removed-unknown-citations note)
    runId        the run that produced it (null when unknown)
    outdated     true (set by this module) on a row a newer review no longer
                 reports but that a user had replied to: kept as resolved
                 history

The section-level verdict - `okToKeep`, `suggestedEdits`, `retrievalQueries`,
`issueCount`, `runId`, `reviewedAt` - is **node-level**: `outline_nodes.
review_summary` (set by `graph_import` together with the content). It is a
property of the section's latest review, replaced wholesale each time, with no
card lifecycle (nothing to dismiss, no history), and the frontend gets it with
the outline it loads anyway; a section-level review row would be one more kind
of card to special-case everywhere.

**Idempotency** (`sync_node_reviews`): re-importing the same run, a later run,
a regenerate of one node and a resume all call it with that node's current
review. Issues are matched to existing rows by `issueKey`:

* known issue, row live  -> the row is kept with its replies and state
  (`resolved` stays resolved); only its anchor, payload and open/orphaned
  state are refreshed;
* known issue, row deleted by a user (soft-deleted, not superseded) or
  resolved -> the issue does not come back (a dismissed issue stays dismissed);
* new issue that rewords one a person dismissed (deleted it, or resolved it
  as dismissed: `payload.dismissed`, set by Dismiss and by accepting a copilot
  suggestion that found nothing to change) -> no row either, so a reviewer
  rewording an issue does not bring it back as if nobody had looked (issue
  #434). Rewording means: an LLM reviewer's (or consistency pass's) issue of
  the same type, on the same quoted text, no more severe; each dismissed row
  absorbs one new issue, and none while an undismissed live row holds that
  place (its issue is the one being reworded). Whole-section issues (no
  quote), citation-check verdicts and issues resolved by a fix that changed
  the text match by key only;
* new issue -> a new row;
* a live row whose issue the new review no longer reports: `resolved` rows
  stay as they are; an open row with replies becomes `resolved` +
  `payload.outdated` (history); an open row nobody touched is soft-deleted
  (`payload.superseded = true`, so a later import can tell it from a user's
  delete).

Reviews never count in the comment/suggestion badges; the outline carries
them as their own per-node counts (`openMajorIssueCount`/`openMinorIssueCount`,
issue #310), and `GET /projects/{id}/review` serves the book-wide overview.
"""
from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from engine.agents.models import normalize_severity
from engine.util.anchors import make_anchor, resolve_quote

from api.application.review_rounds import ParsedRound
from api.domain.models import CommentKind, CommentStatus, NodeComment, ReviewRound
from api.domain.ports import CommentRepository

MAX_BODY = 20_000
MAX_LIST_ITEMS = 50
MAX_ITEM_CHARS = 2_000


@dataclass
class ParsedIssue:
    key: str
    body: str
    anchor: dict | None
    payload: dict


@dataclass
class ImportedReview:
    """A section's review as one run delivered it: its issues (the cards) and
    its revision rounds (`api.application.review_rounds`)."""

    issues: list[ParsedIssue]
    rounds: list[ParsedRound] = field(default_factory=list)
    run_id: uuid.UUID | None = None


def _text(value: Any, limit: int = MAX_BODY) -> str:
    # Postgres text columns reject NUL and anything that is not valid UTF-8
    # (a lone surrogate a model emitted).
    text = (value if isinstance(value, str) else "").replace("\x00", "")[:limit]
    return text.encode("utf-8", "replace").decode("utf-8")


def _flag(value: Any, default: bool = True) -> bool:
    """A JSON-ish boolean: `"false"`/`"no"`/`"0"` mean false, `null` the default."""
    if isinstance(value, str):
        return value.strip().lower() not in ("false", "no", "0", "n", "")
    if value is None:
        return default
    return bool(value)


def _norm(value: str) -> str:
    return " ".join(value.split())


DISMISSED = "dismissed"
# Sources whose wording changes from one review to the next (an LLM's).
_REWORDED_SOURCES = frozenset({"reviewer", "consistency"})
_SEVERITY_RANK = {"minor": 0, "major": 1}


def _spot(payload: dict) -> tuple[str, str] | None:
    """Where an LLM reviewer's issue is: its type and quoted text (None for a
    whole-section issue or another source's)."""
    quote = _norm(str(payload.get("quote") or ""))
    if not quote or payload.get("source", "reviewer") not in _REWORDED_SOURCES:
        return None
    return (_norm(str(payload.get("type") or "")), quote)


def _dismissed_by_person(row: NodeComment) -> bool:
    if row.deleted_at is not None:
        return not row.payload.get("superseded")  # a user's delete
    return row.status == CommentStatus.RESOLVED and bool(row.payload.get(DISMISSED))


def _rewords_a_dismissed(
    payload: dict, dismissed_spots: dict[tuple[str, str], list[str]], held_spots: set[tuple[str, str]]
) -> bool:
    """The new issue rewords one a person dismissed: same place, no more severe,
    the place not held by a live issue. Takes that dismissed row's entry."""
    spot = _spot(payload)
    if spot is None or spot in held_spots or not dismissed_spots.get(spot):
        return False
    rank = _SEVERITY_RANK.get(str(payload.get("severity") or "major"), 1)
    for index, severity in enumerate(dismissed_spots[spot]):
        if rank <= _SEVERITY_RANK.get(severity, 1):
            del dismissed_spots[spot][index]
            return True
    return False


def issue_key(issue_type: str, quote: str, description: str) -> str:
    raw = "\x1f".join((_norm(issue_type), _norm(quote), _norm(description)))
    return hashlib.sha256(raw.encode("utf-8", "replace")).hexdigest()[:32]


def _source_of(issue_type: str, description: str) -> str:
    if issue_type.startswith("consistency:") or issue_type == "consistency":
        return "consistency"
    if issue_type == "citation" and description.startswith("Removed citations"):
        return "citation"
    return "reviewer"


def _severity(value: Any) -> str:
    return "major" if normalize_severity(value) in ("major", "critical") else "minor"


def resolve_issue_anchor(content: str, issue: dict[str, Any]) -> dict | None:
    """The anchor of one reviewer issue in `content`: None for a whole-section
    issue (no quote); otherwise the engine's own offsets if they still index the
    quote (they were written against the same file), else the quote re-resolved
    tolerantly; an orphan anchor (`start`/`end` null) when it cannot be found."""
    quote = issue.get("quote")
    if not isinstance(quote, str) or not quote.strip():
        return None
    start, end = issue.get("start"), issue.get("end")
    if (
        isinstance(start, int) and isinstance(end, int)
        and not isinstance(start, bool) and not isinstance(end, bool)
        and 0 <= start < end <= len(content) and content[start:end] == quote
    ):
        return make_anchor(content, start, end)
    return resolve_quote(content, quote)


def parse_review(
    review: dict[str, Any], content: str, run_id: uuid.UUID | None
) -> tuple[list[ParsedIssue], dict[str, Any]]:
    """`(issues, summary)` of a section review; issues with the same key are
    reported once."""
    ok_to_keep = _flag(review.get("ok_to_keep"), True)
    parsed: dict[str, ParsedIssue] = {}
    for raw in review.get("issues") or []:
        if not isinstance(raw, dict):
            continue
        issue_type = _text(raw.get("type"), 200).strip() or "other"
        description = _text(raw.get("description")).strip()
        quote = _text(raw.get("quote"))
        key = issue_key(issue_type, quote, description)
        if key in parsed:
            continue
        anchor = resolve_issue_anchor(content, {**raw, "quote": quote})
        parsed[key] = ParsedIssue(
            key=key,
            body=description,
            anchor=anchor,
            payload={
                "issueKey": key,
                "type": issue_type,
                "severity": _severity(raw.get("severity")),
                "requiredFix": _text(raw.get("required_fix")),
                "replaceFrom": _text(raw.get("replace_from")),
                "replaceTo": _text(raw.get("replace_to")),
                "quote": anchor["quote"] if anchor else "",
                "okToKeep": ok_to_keep,
                "source": _source_of(issue_type, description),
                "runId": str(run_id) if run_id else None,
            },
        )

    def strings(value: Any) -> list[str]:
        if not isinstance(value, list):
            return []
        return [_text(v, MAX_ITEM_CHARS) for v in value if isinstance(v, str) and v.strip()][
            :MAX_LIST_ITEMS
        ]

    summary = {
        "okToKeep": ok_to_keep,
        "issueCount": len(parsed),
        "suggestedEdits": strings(review.get("suggested_edits")),
        "retrievalQueries": strings(review.get("retrieval_queries")),
        "runId": str(run_id) if run_id else None,
        "reviewedAt": datetime.now(timezone.utc).isoformat(),
    }
    return list(parsed.values()), summary


def _status_for(anchor: dict | None, current: CommentStatus | None = None) -> CommentStatus:
    if current == CommentStatus.RESOLVED:
        return CommentStatus.RESOLVED
    if anchor is not None and anchor.get("start") is None:
        return CommentStatus.ORPHANED
    return CommentStatus.OPEN


async def sync_node_reviews(
    comments: CommentRepository,
    *,
    project_id: uuid.UUID,
    node_id: uuid.UUID,
    review: ImportedReview,
    now: datetime | None = None,
    only_types: frozenset[str] | None = None,
) -> None:
    """Make the node's review rows match the review's issues (see the module
    docstring) and replace its revision rounds with the review's. Writes
    without committing; the caller commits with its other writes.

    `only_types` (a citation check, issue #386): only the rows and issues of
    these types take part - every other card, and the rounds, stay as they
    are."""
    now = now or datetime.now(timezone.utc)
    issues = review.issues
    if only_types is not None:
        issues = [issue for issue in issues if issue.payload.get("type") in only_types]
    else:
        await _replace_rounds(comments, project_id, node_id, review, now)
    roots, reply_counts = await comments.list_reviews_for_node(node_id)
    if only_types is not None:
        roots = [row for row in roots if row.payload.get("type") in only_types]
    await _sync_rows(comments, project_id, node_id, issues, roots, reply_counts, now)


async def _replace_rounds(
    comments: CommentRepository,
    project_id: uuid.UUID,
    node_id: uuid.UUID,
    review: ImportedReview,
    now: datetime,
) -> None:
    await comments.replace_review_rounds(
        project_id,
        node_id,
        [
            ReviewRound(
                id=uuid.uuid4(),
                project_id=project_id,
                node_id=node_id,
                run_id=review.run_id,
                round=r.round,
                before_markdown=r.before,
                after_markdown=r.after,
                summary=r.summary,
                issues=r.issues,
                new_issues=r.new_issues,
                hunks=r.hunks,
                kept=r.kept,
                created_at=now,
            )
            for r in review.rounds
        ],
    )


async def _sync_rows(
    comments: CommentRepository,
    project_id: uuid.UUID,
    node_id: uuid.UUID,
    issues: list[ParsedIssue],
    roots: list[NodeComment],
    reply_counts: dict[uuid.UUID, int],
    now: datetime,
) -> None:
    live: dict[str, NodeComment] = {}
    dismissed: set[str] = set()
    # Where a person dismissed an issue: (type, quote) -> the severities dismissed there, one
    # entry per dismissed row (each absorbs one reworded issue).
    dismissed_spots: dict[tuple[str, str], list[str]] = {}
    held_spots: set[tuple[str, str]] = set()  # places an undismissed live row holds
    keyless_live: list[NodeComment] = []
    for row in roots:
        key = row.payload.get("issueKey")
        spot = _spot(row.payload)
        if spot is not None:
            if _dismissed_by_person(row):
                dismissed_spots.setdefault(spot, []).append(str(row.payload.get("severity") or "major"))
            elif row.deleted_at is None and row.status != CommentStatus.RESOLVED:
                held_spots.add(spot)
        if row.deleted_at is not None:
            if key and not row.payload.get("superseded"):
                dismissed.add(key)  # a user's delete: the issue stays dismissed
            continue
        if not key:
            keyless_live.append(row)
        elif key not in live:
            live[key] = row
        else:  # a duplicate (should not exist): treat as stale
            keyless_live.append(row)

    new_keys = {issue.key for issue in issues}
    new_rows: list[NodeComment] = []
    refresh: list[dict[str, Any]] = []
    for issue in issues:
        row = live.get(issue.key)
        if row is None:
            if issue.key in dismissed or _rewords_a_dismissed(issue.payload, dismissed_spots, held_spots):
                continue
            row_id = uuid.uuid4()
            new_rows.append(
                NodeComment(
                    id=row_id,
                    project_id=project_id,
                    node_id=node_id,
                    kind=CommentKind.REVIEW,
                    author_id=None,
                    anchor=issue.anchor,
                    status=_status_for(issue.anchor),
                    thread_id=row_id,
                    parent_id=None,
                    body_markdown=issue.body,
                    payload=issue.payload,
                    created_at=now,
                    updated_at=now,
                )
            )
            continue
        # Same issue again: keep the row (replies, state); refresh the rest.
        current = row.status
        if row.payload.get("outdated"):
            current = CommentStatus.OPEN  # reported again: no longer history
        status = _status_for(issue.anchor, current)
        payload = dict(issue.payload)  # a fresh payload: `outdated` is dropped
        if row.payload.get(DISMISSED):
            payload[DISMISSED] = True  # a person's dismissal outlives the refresh
        if (
            status != row.status
            or payload != row.payload
            or issue.anchor != row.anchor
        ):
            refresh.append(
                {"id": row.id, "anchor": issue.anchor, "status": status.value, "payload": payload}
            )

    superseded: list[uuid.UUID] = []
    outdated: list[dict[str, Any]] = []
    for key, row in list(live.items()):
        if key in new_keys:
            continue
        if row.status == CommentStatus.RESOLVED:
            continue
        if reply_counts.get(row.id):
            outdated.append(
                {
                    "id": row.id,
                    "anchor": row.anchor,
                    "status": CommentStatus.RESOLVED.value,
                    "payload": {**row.payload, "outdated": True},
                }
            )
        else:
            superseded.append(row.id)
    for row in keyless_live:
        if row.status != CommentStatus.RESOLVED and not reply_counts.get(row.id):
            superseded.append(row.id)

    if refresh or outdated:
        await comments.bulk_update([*refresh, *outdated])
    await comments.supersede(superseded)
    if new_rows:
        await comments.add_many(new_rows)


__all__ = [
    "ImportedReview",
    "ParsedIssue",
    "issue_key",
    "parse_review",
    "resolve_issue_anchor",
    "sync_node_reviews",
]
