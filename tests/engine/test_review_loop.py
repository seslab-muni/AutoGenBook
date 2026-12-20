"""The review/revise loop (issue #249): the re-review after a revision is a
verification of the previous issues plus only serious new problems."""

from __future__ import annotations

import json
from pathlib import Path

from engine.agents.models import IssueCheck, ReviewIssue, SectionReview, SectionVerification
from fake_llm import FakeLLM
from helpers import api_run, make_work_dir
import responders
from responders import node_key_of


BODY = "In 1820 the engine was planned. It is important to say more. For instance, a table of squares."


def _review() -> SectionReview:
    return SectionReview(ok_to_keep=False, issues=[
        ReviewIssue(type="grounding", severity="critical", description="Unsupported date.", required_fix="Cite or drop it.", quote="In 1820"),
        ReviewIssue(type="coverage", severity="major", description="No example.", required_fix="Add one."),
        ReviewIssue(type="style", severity="minor", description="Filler.", required_fix="Cut it.", quote="It is important"),
    ])


def test_verification_keeps_only_open_issues_and_serious_new_ones() -> None:
    verification = SectionVerification(
        checks=[
            IssueCheck(id=1, fixed=True),
            IssueCheck(id=2, fixed=False, quote="For instance", note="The example has no source."),
            # issue 3 got no verdict: it stays open
            IssueCheck(id=7, fixed=True),  # an id the review does not have is ignored
        ],
        new_issues=[
            ReviewIssue(type="redundancy", severity="major", description="Paragraph 3 repeats paragraph 1.", required_fix="Delete it."),
            ReviewIssue(type="style", severity="minor", description="A nit the verifier should not report."),
        ],
        retrieval_queries=["a", "b", "c", "d"],
    )
    review = verification.to_review(_review(), BODY)
    assert [i.type for i in review.issues] == ["coverage", "style", "redundancy"]
    coverage = review.issues[0]
    assert coverage.quote == "For instance" and coverage.required_fix == "Add one. (Still open after the revision: The example has no source.)"
    assert review.issues[1].quote == "It is important"  # unverified: kept as it was
    assert not review.ok_to_keep and review.needs_revision
    assert review.retrieval_queries == ["a", "b", "c"]


def test_verification_with_everything_fixed_ends_the_loop() -> None:
    review = SectionVerification(checks=[IssueCheck(id=n, fixed=True) for n in (1, 2, 3)]).to_review(_review(), BODY)
    assert review.issues == [] and review.ok_to_keep and not review.needs_revision
    # Only minor issues left open: nothing to revise.
    minor_open = SectionVerification(checks=[IssueCheck(id=1, fixed=True), IssueCheck(id=2, fixed=True)]).to_review(_review(), BODY)
    assert [i.severity for i in minor_open.issues] == ["minor"] and minor_open.ok_to_keep and not minor_open.needs_revision


def test_the_loop_verifies_revisions_and_review_files_show_only_open_issues(tmp_path: Path) -> None:
    work = make_work_dir(tmp_path)
    fake = FakeLLM()
    run = api_run(work, fake, outline="generate")
    assert run.exit_code == 0, run.text
    reviews = fake.chat_calls("SectionReview")
    verifications = fake.chat_calls("SectionVerification")
    # Revisions of the loop (consistency patches use the reviser too, without a verification).
    revisions = [c for c in fake.chat_calls("SectionRevision") if "do not add new ones" not in c.user]
    # One full review per leaf, then one verification per revision - never a second full review.
    assert len(reviews) == len({node_key_of(c.prompt) for c in reviews}) == 12
    assert len(verifications) == len(revisions) > 0
    for call in verifications:
        previous = json.loads(call.user.split("```json\n", 1)[1].split("\n```", 1)[0])
        assert [issue["id"] for issue in previous] == list(range(1, len(previous) + 1))
        assert all("start" not in issue for issue in previous)
    # Some leaves needed a second round (the fake verifier left an issue open), none a third.
    rounds = {}
    for path in (run.out_dir / "section_reviews").glob("*_revised.json"):
        data = json.loads(path.read_text(encoding="utf-8"))
        if "revision_rounds" not in data:  # consistency findings of a leaf the loop kept as drafted
            continue
        rounds[path.name] = data["revision_rounds"]
        # The fake verifier fixes everything in the end: the cards show nothing that was fixed.
        assert [i for i in data["issues"] if not i["type"].startswith("consistency")] == []
        assert data["ok_to_keep"] is True
    assert set(rounds.values()) == {1, 2}


def test_the_verifier_is_shown_what_the_revision_removed(tmp_path: Path) -> None:
    from engine.pipeline.text import removed_sentences

    assert removed_sentences("A one. B two! C three.\n\nD four.", "A one. C  three. D four.") == "- B two!"
    assert removed_sentences("Same.", "Same.") == "(nothing removed)"
    assert removed_sentences("Long sentence one. Long sentence two. Long sentence three.", "", limit=40).endswith("... and 1 more")
    fake = FakeLLM()
    run = api_run(make_work_dir(tmp_path), fake, outline="generate")
    assert run.exit_code == 0, run.text
    # The fake reviser rewrites a redundant span away: its verifier sees the sentence that went.
    prompts = [c.user for c in fake.chat_calls("SectionVerification")]
    assert prompts and all("Sentences the revision removed:" in p for p in prompts)
    assert any("(nothing removed)" not in p.split("Sentences the revision removed:")[1].split("Revised text:")[0] for p in prompts)


def test_an_open_issue_points_only_at_text_that_is_still_there() -> None:
    previous = SectionReview(ok_to_keep=False, issues=[
        ReviewIssue(type="terminology", severity="major", description="d", required_fix="Use 'machine'.",
                    quote="the engine was planned", replace_from="engine", replace_to="machine"),
        ReviewIssue(type="grounding", severity="major", description="d", required_fix="Cite it.", quote="a sentence the revision rewrote"),
    ])
    body = "The engine was planned in 1820. A table of squares follows."
    verification = SectionVerification(checks=[
        IssueCheck(id=1, fixed=False, quote="The engine was planned", note="Still 'engine'."),
        IssueCheck(id=2, fixed=False, quote="a quote the verifier made up", note="No source."),
    ])
    first, second = verification.to_review(previous, body).issues
    assert first.quote == "The engine was planned" and (first.replace_from, first.replace_to) == ("", "")
    assert second.quote == ""  # neither quote is in the text: the card covers the whole section
    # The note of the latest verification replaces the earlier one instead of piling up.
    noted = SectionVerification(checks=[IssueCheck(id=1, fixed=False, note="Cite (Smith 2020) properly.")]).to_review(
        SectionReview(ok_to_keep=False, issues=[first]), body)
    again = SectionVerification(checks=[IssueCheck(id=1, fixed=False, note="Now this.")]).to_review(
        SectionReview(ok_to_keep=False, issues=noted.issues), body)
    assert again.issues[0].required_fix == "Use 'machine'. (Still open after the revision: Now this.)"
    # An unchanged quote keeps its literal replacement.
    kept = SectionVerification(checks=[]).to_review(SectionReview(ok_to_keep=False, issues=[ReviewIssue(
        severity="minor", quote="A table of squares", replace_from="squares", replace_to="cubes")]), body)
    assert (kept.issues[0].replace_from, kept.issues[0].replace_to) == ("squares", "cubes")


def test_removed_lines_of_a_list_are_told_one_by_one() -> None:
    from engine.pipeline.text import removed_sentences

    before = "Machines:\n- the Difference Engine in 1822\n- the Analytical Engine in 1837\n- the Z3"
    after = "Machines:\n- the Difference Engine in 1822\n- the Analytical Engine\n- the Z3"
    assert removed_sentences(before, after) == "- - the Analytical Engine in 1837"


def _rounds(run) -> dict[str, int]:
    rounds = {}
    for path in (run.out_dir / "section_reviews").glob("*_revised.json"):
        data = json.loads(path.read_text(encoding="utf-8"))
        if "revision_rounds" in data:  # else: consistency findings of a leaf the loop kept as drafted
            rounds[path.name.removesuffix("_revised.json")] = data["revision_rounds"]
    return rounds


def test_a_serious_problem_the_revision_introduced_earns_another_round(tmp_path: Path) -> None:
    def verifier(call):
        out = responders.respond(call)
        if call.prompt.count("(revised)") == 1:
            out["new_issues"] = [{"type": "redundancy", "severity": "major", "description": "Paragraph 2 repeats paragraph 1.",
                                  "required_fix": "Delete it.", "quote": "", "replace_from": "", "replace_to": ""}]
        return out

    fake = FakeLLM(overrides={"SectionVerification": verifier})
    run = api_run(make_work_dir(tmp_path), fake, outline="generate")
    assert run.exit_code == 0, run.text
    rounds = _rounds(run)
    assert rounds and set(rounds.values()) == {2}
