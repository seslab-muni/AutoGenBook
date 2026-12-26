"""Issue #372: an issue whose required fix is no change never becomes a card, and a consistency
patch is told to inflect a term it replaces."""

from __future__ import annotations

import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
import responders
from fake_llm import FakeLLM
from helpers import api_run, make_work_dir

from engine.agents.models import ReviewIssue, SectionReview
from engine.events import MemorySink
from engine.pipeline.book import INFLECT_REPLACED_TERMS, BookRun
from engine.pipeline.text import no_fix_needed

NO_OP = "No change needed. This is correct."


@pytest.mark.parametrize("fix", [
    "None. This is correct.", NO_OP, "N/A", "Nothing to fix.", "None required.", "Not required.", "Keep as is.",
    "No change needed.", "No changes.", "No revision needed at this stage.", "This is fine as written.", "OK as is.",
    "Žádná změna není nutná.", "Není třeba nic měnit.", "Nic není třeba měnit.", "Žádné úpravy nejsou potřeba.",
    "Bez úprav.", "Beze změn.", "Ponechat beze změny.", "This is correct.", "Žádná změna není potřebná.",
])
def test_a_fix_that_says_only_that_nothing_needs_changing_is_recognised(fix: str) -> None:
    assert no_fix_needed(fix)


@pytest.mark.parametrize("fix", [
    "Nonetheless, replace the term.", "None of the claims is cited: add citations.", "Normalize the terms.",
    "No more than two examples should remain; cut the third.", "Replace the term; no other change needed.",
    "Nothing else belongs here: move the paragraph to the next section.", "Standardize terminology across all sections.", "",
    # It opens as if nothing were needed, then goes on: whatever it says next, it is kept (issue #372's review).
    "No structural change is needed; just replace 'a' with 'b'.", "No major change is required, but cite the source.",
    "No change needed; the term should be replaced with 'Y'.", "No change needed except to correct 1989 to 1998.",
    "No further change required beyond adding a citation.", "No immediate fix required, but consider adding an example.",
    "None; the number must read 42.", "No change needed in this section; Section 3 uses 'Y' and should be updated.",
    "The term is correct, but define it at its first use.", "None, but replace X.", "N/A: delete the sentence.",
    "No action strictly required; if expanding, the paragraph could benefit from one more sentence.",
    "No immediate fix required, but monitor for clarity.",
])
def test_a_fix_that_goes_on_is_kept(fix: str) -> None:
    assert not no_fix_needed(fix)


def test_a_degenerate_repetition_is_answered_at_once() -> None:
    start = time.perf_counter()
    for phrase in ("nic není třeba ", "This is fine as is. ", "Ponechat beze změny. "):
        assert not no_fix_needed(phrase * 40 + "x")
    assert time.perf_counter() - start < 0.5


def _issue(fix: str, severity: str = "minor", type_: str = "length", replace_from: str = "") -> ReviewIssue:
    return ReviewIssue(type=type_, severity=severity, description="d", required_fix=fix, replace_from=replace_from, replace_to="x" if replace_from else "")


def test_the_verdict_changes_only_for_a_dropped_serious_issue() -> None:
    run = SimpleNamespace(sink=MemorySink(), _log_idle=lambda key, idle: None)
    real, idle = _issue("Add an example."), _issue("None. This is correct.")
    # A dropped minor no-op: the reviewer's own verdict stands.
    review = BookRun._without_idle_issues(run, "1-1", SectionReview(ok_to_keep=False, issues=[real, idle]))
    assert review.issues == [real] and review.ok_to_keep is False
    # A dropped major no-op with nothing serious left: the section is no longer rejected for it.
    review = BookRun._without_idle_issues(run, "1-1", SectionReview(ok_to_keep=False, issues=[real, _issue("No change needed.", "major")]))
    assert review.issues == [real] and review.ok_to_keep is True
    # Never dropped: a literal replacement, a grounding or citation issue.
    kept = [_issue("None.", replace_from="a"), _issue("None.", type_="grounding"), _issue("None.", type_="citation")]
    assert BookRun._without_idle_issues(run, "1-1", SectionReview(ok_to_keep=True, issues=kept)).issues == kept


def test_no_op_issues_are_dropped_and_a_patch_is_told_to_inflect(tmp_path: Path) -> None:
    def review(call):  # noqa: ANN001 - the fake review plus one issue that asks for nothing, and one kept
        out = responders.respond(call)
        out["issues"].append({"type": "length", "severity": "major", "description": "Slightly short.", "required_fix": NO_OP,
                              "quote": "", "replace_from": "", "replace_to": ""})
        # Never dropped: a grounding issue goes to the citation check and the reviser whatever its fix says.
        out["issues"].append({"type": "grounding", "severity": "minor", "description": "Uncited.", "required_fix": f"{NO_OP} (grounding)",
                              "quote": "", "replace_from": "", "replace_to": ""})
        # The reviewer's own verdict stands: only the dropped major issue made it reject the section.
        out["ok_to_keep"] = False
        return out

    def consistency(call):  # noqa: ANN001 - the fake report plus a finding that asks for nothing
        out = responders.respond(call)
        keys = [k for f in out["findings"] for k in f["node_keys"]]
        out["findings"].append({"type": "contradiction", "severity": "minor", "node_keys": keys[:1], "description": "Maybe.", "required_fix": NO_OP})
        return out

    fake = FakeLLM(overrides={"SectionReview": review, "ConsistencyReport": consistency})
    run = api_run(make_work_dir(tmp_path), fake, outline="generate")
    assert run.exit_code == 0, run.text
    fixes = [i["required_fix"] for p in (run.out_dir / "section_reviews").glob("*.json")
             for i in json.loads(p.read_text(encoding="utf-8")).get("issues") or []]
    assert fixes and NO_OP not in fixes and f"{NO_OP} (grounding)" in fixes
    report = json.loads((run.out_dir / "consistency_report.json").read_text(encoding="utf-8"))
    assert report["findings"] and all(f["required_fix"] != NO_OP for f in report["findings"])
    assert [f["required_fix"] for f in report["dropped_no_change"]] == [NO_OP]
    # The no-op major issue did not send a section to revision on its own: a section whose
    # reviewer otherwise accepted it was not revised.
    graph = run.graph()
    parents = {p for p, _c in graph["edges"]}
    leaves = [k for k in graph["nodes"] if k != "book" and k not in parents]
    accepted = [k for k in leaves if responders.stable_int("review", k) % 3 != 0]
    assert accepted
    for key in accepted:
        rounds = run.out_dir / "section_revisions" / f"{key}.json"
        assert not rounds.exists() or not json.loads(rounds.read_text(encoding="utf-8")).get("rounds")
    patches = [c for c in fake.chat_calls("SectionRevision") if "Refer back to the earlier introduction" in c.user]
    assert patches and all(INFLECT_REPLACED_TERMS in c.user for c in patches)


def test_every_drop_is_logged() -> None:
    sink = MemorySink()
    BookRun._log_idle(SimpleNamespace(sink=sink), "1-1", [_issue("None. This is correct.")])
    BookRun._log_idle(SimpleNamespace(sink=sink), None, [_issue("Keep as is.")])
    assert [(e["level"], e["node_key"]) for e in sink.events] == [("debug", "1-1"), ("debug", None)]
    assert sink.events[0]["message"].startswith("Section 1-1: dropped 1 issue(s)")
    assert sink.events[1]["message"].startswith("Consistency pass: dropped 1 issue(s)")
