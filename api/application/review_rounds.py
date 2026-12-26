"""What each revision round of a section did (issue #310).

The engine writes `out/section_revisions/<key>.json` (`engine.pipeline.rounds`):
per round the text before and after it, the reviewer issues it answered with
the verifier's outcome (`fixed`, `open`, `unchecked`, `recited` / `rewritten` (A2b: the
engine repaired the unsupported citation - re-cited it to an excerpt that states the sentence, or
rewrote the sentence to its excerpt - before the reviser), or `citation_removed`:
the round removed a citation the check found unsupported and kept the
sentence, issue #363) and the serious problems it introduced. `graph_import` hands it here together with the section's review
(`api.application.review_import.ImportedReview`), and the rows land in
`node_review_rounds`, with the word-level hunks `before` -> `after`
(`engine.util.textdiff`, the suggestions' own diff) computed once at import.
A round the engine undid because it left the section worse (`kept` false,
issue #319) is kept as what happened, but fixed nothing and raised nothing in
the section's text: the counts below leave it out.

**Lifecycle.** The rounds belong to the review they came with: whenever a run
imports a review of the section, its rounds replace the old ones (soft-deleted;
a review with no revision leaves none). A run that does not review the section
(a locked section, another section's regenerate) leaves them alone, and so do
the author's edits: the rounds are the history of what the engine's revision
did, shown as such, never a diff against today's text. Only the latest
review's rounds are kept live.

Each issue that is still open is linked, when served, to the section's live
review card for it (same type and description: the card's quote and required
fix may have been rewritten by the verifier), so the app can offer that card's
actions; a `citation_removed` one to the `unsupported_claim` card on the
sentence it left uncited.

The section's `reviewSummary` gains `revisionRounds`, `raisedIssues` (the
issues the first review raised plus the serious ones the rounds introduced;
without a revision, the review's own issue count) and `fixedIssues` (verdicts
`fixed` over all rounds): the numbers of the review overview's "Fixed" column.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from engine.agents.models import UNSUPPORTED_CLAIM, normalize_severity
from engine.util.anchors import resolve_quote
from engine.util.textdiff import diff_hunks

from api.domain.models import NodeComment

# A section's text: well past any real section, short of anything absurd.
MAX_TEXT = 1_000_000
MAX_FIELD = 20_000
MAX_ISSUES = 200
OUTCOMES = ("fixed", "open", "unchecked", "citation_removed", "recited", "rewritten")
# The `reviewSummary` keys `round_counts` adds.
ROUND_COUNT_KEYS = ("revisionRounds", "raisedIssues", "fixedIssues")


def _text(value: Any, limit: int = MAX_FIELD) -> str:
    # Postgres text columns reject NUL and anything that is not valid UTF-8.
    text = (value if isinstance(value, str) else "").replace("\x00", "")[:limit]
    return text.encode("utf-8", "replace").decode("utf-8")


def _offset(value: Any, length: int) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= length:
        return value
    return None


def _span(raw: dict[str, Any], start_key: str, end_key: str, length: int) -> tuple[int | None, int | None]:
    start, end = _offset(raw.get(start_key), length), _offset(raw.get(end_key), length)
    if start is None or end is None or end < start:
        return None, None
    return start, end


def _issue(raw: dict[str, Any], before_length: int, after_length: int, number: int) -> dict[str, Any]:
    start, end = _span(raw, "start", "end", before_length)
    open_start, open_end = _span(raw, "open_start", "open_end", after_length)
    outcome = raw.get("outcome")
    return {
        "number": number,
        "type": _text(raw.get("type"), 200).strip() or "other",
        "severity": "major" if normalize_severity(raw.get("severity")) in ("major", "critical") else "minor",
        "description": _text(raw.get("description")).strip(),
        "requiredFix": _text(raw.get("required_fix")),
        "quote": _text(raw.get("quote")),
        "start": start,
        "end": end,
        "outcome": outcome if outcome in OUTCOMES else "unchecked",
        "note": _text(raw.get("note")),
        "openStart": open_start,
        "openEnd": open_end,
        **({"repair": _repair(raw["repair"])} if isinstance(raw.get("repair"), dict) else {}),
    }


def _repair(raw: dict[str, Any]) -> dict[str, Any]:
    """A2b: what the engine's repair changed - the sentence before and after, and the key it
    cites instead (re-cited)."""
    return {"before": _text(raw.get("before")), "after": _text(raw.get("after")), "newKey": _text(raw.get("new_key"), 400)}


def _new_issue(raw: dict[str, Any], after_length: int) -> dict[str, Any]:
    start, end = _span(raw, "start", "end", after_length)
    return {
        "type": _text(raw.get("type"), 200).strip() or "other",
        "severity": "major" if normalize_severity(raw.get("severity")) in ("major", "critical") else "minor",
        "description": _text(raw.get("description")).strip(),
        "requiredFix": _text(raw.get("required_fix")),
        "start": start,
        "end": end,
    }


@dataclass
class ParsedRound:
    round: int
    before: str
    after: str
    summary: str
    issues: list[dict[str, Any]] = field(default_factory=list)
    new_issues: list[dict[str, Any]] = field(default_factory=list)
    hunks: list[dict[str, Any]] = field(default_factory=list)
    kept: bool = True


def parse_rounds(data: Any) -> list[ParsedRound]:
    """The rounds of one `section_revisions/<key>.json`, in order, with their
    hunks; malformed entries are skipped."""
    rounds = data.get("rounds") if isinstance(data, dict) else None
    out: list[ParsedRound] = []
    for raw in rounds if isinstance(rounds, list) else []:
        if not isinstance(raw, dict):
            continue
        number = raw.get("round")
        if not isinstance(number, int) or isinstance(number, bool) or number < 1:
            continue
        before, after = _text(raw.get("before"), MAX_TEXT), _text(raw.get("after"), MAX_TEXT)
        issues = [i for i in raw.get("issues") or [] if isinstance(i, dict)][:MAX_ISSUES]
        new = [i for i in raw.get("new_issues") or [] if isinstance(i, dict)][:MAX_ISSUES]
        out.append(
            ParsedRound(
                round=number,
                before=before,
                after=after,
                summary=_text(raw.get("summary")),
                issues=[_issue(i, len(before), len(after), n) for n, i in enumerate(issues, start=1)],
                new_issues=[_new_issue(i, len(after)) for i in new],
                hunks=[h.to_dict() for h in diff_hunks(before, after)],
                # Only an explicit `false` undoes: files from before #319 have no field.
                kept=raw.get("kept") is not False,
            )
        )
    out.sort(key=lambda r: r.round)
    return out


def round_counts(rounds: list[ParsedRound], open_issue_count: int) -> dict[str, int]:
    """The `reviewSummary` numbers of the overview's "Fixed" column."""
    if not rounds:
        return {"revisionRounds": 0, "raisedIssues": open_issue_count, "fixedIssues": 0}
    raised = len(rounds[0].issues) + sum(len(r.new_issues) for r in rounds if r.kept)
    # A repaired citation (A2b) counts as fixed even in a round the loop undid: the repair stands.
    fixed = sum(
        1 for r in rounds for i in r.issues
        if (i["outcome"] == "fixed" and r.kept) or i["outcome"] in ("recited", "rewritten")
    )
    return {"revisionRounds": len(rounds), "raisedIssues": raised, "fixedIssues": fixed}


def _claim_card(issue: dict[str, Any], after: str, claims: list[NodeComment]) -> NodeComment | None:
    """The `unsupported_claim` card on the sentence a removed citation left
    uncited: its quote where the round's text `after` has it (`openStart`/
    `openEnd`), else that quote resolved in `after` tolerantly (a later pass
    may have changed the sentence's typography) and overlapping it."""
    start, end = issue.get("openStart"), issue.get("openEnd")
    if not (isinstance(start, int) and isinstance(end, int) and 0 <= start < end <= len(after)):
        return None
    sentence = after[start:end]
    for card in claims:
        if card.payload.get("quote") == sentence:
            return card
    for card in claims:
        found = resolve_quote(after, str(card.payload.get("quote") or ""))
        if found["start"] is not None and found["start"] < end and start < found["end"]:
            return card
    return None


def link_cards(
    issues: list[dict[str, Any]], cards: list[NodeComment], *, kept: bool = True, after: str = ""
) -> list[dict[str, Any]]:
    """Each issue the round did not fix with `commentId`/`commentStatus` of
    the section's review card for it (same type and description), null when
    there is none - and always for a fixed one of a kept round (an undone
    round fixed nothing in the text, so each of its issues may have a card).
    A `citation_removed` issue links to the `unsupported_claim` card whose
    quote is the sentence it left uncited in `after`, the round's text (also
    when a later pass changed its typography; not when it rewrote it)."""
    by_issue: dict[tuple[str, str], NodeComment] = {}
    claims: list[NodeComment] = []
    for card in cards:
        key = (str(card.payload.get("type") or ""), card.body_markdown.strip())
        by_issue.setdefault(key, card)
        if key[0] == UNSUPPORTED_CLAIM and card.payload.get("quote"):
            claims.append(card)
    out = []
    for issue in issues:
        if issue["outcome"] == "citation_removed":
            card = _claim_card(issue, after, claims)
        elif (issue["outcome"] == "fixed" and kept) or issue["outcome"] in ("recited", "rewritten"):
            card = None  # resolved: no card left to act on (a repair stands even in an undone round)
        else:
            card = by_issue.get((issue["type"], issue["description"]))
        out.append(
            {
                **issue,
                "commentId": card.id if card is not None else None,
                "commentStatus": card.status.value if card is not None else None,
            }
        )
    return out
