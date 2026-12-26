"""What each revision round of a section did (issue #310), as a run artifact.

`out/section_revisions/<key>.json`::

    {"version": 1,
     "rounds": [{"round": 1,
                 "before": <the text the round revised (after the round's A2b repairs)>, "after": <the revised text>,
                 "summary": <the reviser's summary>,
                 "issues": [{"number", "type", "severity", "description", "required_fix", "quote",
                             "start", "end",            # the quote in `before` (null: whole section / not found)
                             "outcome",                  # "fixed" | "open" | "unchecked" | "citation_removed"
                                                         # | "recited" | "rewritten" (A2b, with "repair"; "open"
                                                         # when the reviser changed the repaired sentence again)
                             "note", "open_quote",       # the verifier's: what is missing, where it still is
                             "open_start", "open_end"}], # `open_quote` in `after` (null: not found / none)
                 "new_issues": [{"type", "severity", "description", "required_fix", "quote",
                                 "start", "end"}],        # serious problems the round introduced, in `after`
                 "kept": true,                            # false: `after` was undone, the text stayed `before`
                 "dropped_citations": [<key>, ...]}]}     # keys the reviser invented, removed before `after`

One entry per round of the review loop (`BookPipeline._pass_revise`): the
issues are the review the round answered, numbered as the verifier saw them;
each one's outcome is the verifier's verdict (`IssueCheck`), "unchecked" when
it gave none (the loop keeps such an issue open). "citation_removed" (issue
#363): a citation the check found unsupported that the round removed, keeping
the sentence with nothing cited instead - its `open_quote` is that sentence,
which the round's review carries on as an `unsupported_claim` issue (not
repeated under `new_issues`). Offsets are code points.

`after` is the revised text as the verifier saw it, with the citations of keys
the reviser invented already removed (`dropped_citations`, issue #319). A round
that left the section worse (`made_worse`) is undone: `kept` is false, the text
stays `before` and the next round, if any, starts from it - so its `before` is
this round's `before`, not its `after` - and is told what the undone one broke.

The engine never reads this back. It is reset with the section (its draft
deletes it, like the review files), and a resumed revise pass drops the rounds
it redoes. Unlike the version log it is a deliverable (the web app shows what
the review changed), so a failed write fails the pass like a review file would.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from engine.agents.models import SERIOUS, UNSUPPORTED_CLAIM, ReviewIssue, SectionReview, SectionVerification
from engine.util.anchors import resolve_quote
from engine.util.fs import atomic_write_json, read_json

VERSION = 1


def _span(text: str, quote: str) -> tuple[int | None, int | None]:
    if not quote.strip():
        return None, None
    anchor = resolve_quote(text, quote)
    return anchor["start"], anchor["end"]


def _issue(issue: ReviewIssue, text: str) -> dict[str, Any]:
    start, end = _span(text, issue.quote)
    return {
        "type": issue.type, "severity": issue.severity, "description": issue.description,
        "required_fix": issue.required_fix, "quote": issue.quote, "start": start, "end": end,
    }


def made_worse(previous: SectionReview, verification: SectionVerification, before: str) -> list[ReviewIssue]:
    """The serious problems a round introduced when it left the section worse
    than it found it, else []: worse is fixing none of the serious issues it
    answered while introducing a serious problem of its own. A "new" issue
    whose quote the text before the round already had is not the round's (the
    verifier reads the whole text and may report an old problem as new); the
    match is exact (up to typography), so a sentence the round edited - a date
    or a name changed - is the round's. The cost: a problem quoting text that
    also stood before (a paragraph the round duplicated) is not counted. A
    round that fixed a serious issue is kept even when it also broke something:
    what it broke is open in its review, for the next round (issue #319)."""
    fixed = {check.id for check in verification.checks if check.fixed}
    if any(issue.severity in SERIOUS for number, issue in enumerate(previous.issues, start=1) if number in fixed):
        return []
    return [
        issue for issue in verification.new_issues
        if issue.severity in SERIOUS and not (issue.quote.strip() and resolve_quote(before, issue.quote, fuzzy=False)["start"] is not None)
    ]


def round_record(
    number: int, before: str, after: str, summary: str, previous: SectionReview, verification: SectionVerification,
    *, kept: bool = True, dropped_citations: list[str] | None = None,
) -> dict[str, Any]:
    """One round: `previous` is the review the round answered, `verification`
    the verifier's verdict on the revised text `after`; `kept` false when the
    loop undid it."""
    checks = {check.id: check for check in verification.checks}
    issues = []
    removed: set[str] = set()  # the sentences whose unsupported citation the round removed
    for index, issue in enumerate(previous.issues, start=1):
        check = checks.get(index)
        if check is None:
            outcome = "unchecked"
        elif check.citation_removed:
            outcome = "citation_removed"
            removed.add(check.quote)
        else:
            outcome = "fixed" if check.fixed else "open"
        pending = check is not None and (not check.fixed or check.citation_removed)
        open_quote = check.quote if pending else ""
        open_start, open_end = _span(after, open_quote)
        issues.append({
            "number": index, **_issue(issue, before), "outcome": outcome,
            "note": check.note if pending else "",
            "open_quote": open_quote, "open_start": open_start, "open_end": open_end,
        })
    # As `SectionVerification.to_review` keeps them: only the serious ones count. A removed
    # citation's claim is that issue's outcome, not a new problem of its own.
    serious = [
        issue for issue in verification.new_issues
        if issue.severity in SERIOUS and not (issue.type == UNSUPPORTED_CLAIM and issue.quote in removed)
    ]
    return {
        "round": number, "before": before, "after": after, "summary": summary,
        "issues": issues, "new_issues": [_issue(issue, after) for issue in serious],
        "kept": kept, "dropped_citations": list(dropped_citations or []),
    }


class RoundLog:
    """`section_revisions/<key>.json`, one file per leaf (see the module doc)."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder

    def path(self, key: str) -> Path:
        return self.folder / f"{key}.json"

    def rounds(self, key: str) -> list[dict[str, Any]]:
        data = read_json(self.path(key))
        rounds = data.get("rounds") if isinstance(data, dict) else None
        return [r for r in rounds if isinstance(r, dict)] if isinstance(rounds, list) else []

    def record(self, key: str, entry: dict[str, Any]) -> None:
        """Add round `entry["round"]`, dropping any later or equal one (a redo)."""
        kept = [r for r in self.rounds(key) if int(r.get("round") or 0) < entry["round"]]
        self.folder.mkdir(parents=True, exist_ok=True)
        atomic_write_json(self.path(key), {"version": VERSION, "rounds": [*kept, entry]})

    def drop_after(self, key: str, rounds: int) -> None:
        """Forget the rounds after `rounds` (a resumed revise pass redoes them)."""
        if not self.path(key).exists():
            return
        kept = [r for r in self.rounds(key) if int(r.get("round") or 0) <= rounds]
        if kept:
            atomic_write_json(self.path(key), {"version": VERSION, "rounds": kept})
        else:
            self.reset(key)

    def reset(self, key: str) -> None:
        try:
            self.path(key).unlink()
        except FileNotFoundError:
            pass


def repair_entries(repairs: list[Any], before: str, final: str, *, first: int) -> list[dict[str, Any]]:
    """A2b: a round's repaired unsupported citations as entries of its issues,
    numbered from `first`: outcome `recited` (another excerpt of the project's
    sources states the sentence; it cites that one now) or `rewritten` (the
    sentence now says what its cited excerpt states), with the sentence before
    and after and the keys. `before` is the round's (repaired) text; a repair
    whose sentence is not in `final`, the text the round leaves, did not stand
    (the reviser rewrote it again): outcome `open`, the check judges the
    sentence anew."""
    out = []
    for offset, r in enumerate(repairs):
        issue = r.issue
        start, end = _span(before, r.after)
        stood = _stood(final, r)
        out.append({
            "number": first + offset,
            "type": "unsupported_citation",
            "severity": getattr(issue, "severity", "major"),
            "description": getattr(issue, "description", "") or "The cited excerpt does not state this sentence.",
            "required_fix": getattr(issue, "required_fix", ""),
            "quote": r.after, "start": start, "end": end,
            "outcome": r.outcome if stood else "open",
            "note": r.note if stood else "The revision changed the repaired sentence again; the check judges it anew.",
            "open_quote": "", "open_start": None, "open_end": None,
            "repair": {"before": r.before, "after": r.after, "keys": list(r.keys), "new_key": r.new_key},
        })
    return out


def _stood(final: str, r: Any) -> bool:
    """Whether a repair is still in `final` as made: the repaired sentence exactly (a reverted
    re-citation differs only in its key, which a fuzzy match would not notice), still citing the
    key it was re-cited to."""
    anchor = resolve_quote(final, r.after, fuzzy=False)
    if anchor["start"] is None:
        return False
    return not r.new_key or r.new_key in final[anchor["start"]:anchor["end"]]
