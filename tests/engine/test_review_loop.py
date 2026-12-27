"""The review/revise loop (issue #249): the re-review after a revision is a
verification of the previous issues plus only serious new problems."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from engine.agents.models import IssueCheck, ReviewIssue, SectionReview, SectionVerification
from fake_llm import ChatReply, FakeLLM
from helpers import api_argv, api_run, engine_env, make_work_dir, run_cli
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


def _rounds(run) -> dict[str, int]:
    rounds = {}
    for path in (run.out_dir / "section_reviews").glob("*_revised.json"):
        data = json.loads(path.read_text(encoding="utf-8"))
        if "revision_rounds" in data:  # else: consistency findings of a leaf the loop kept as drafted
            rounds[path.name.removesuffix("_revised.json")] = data["revision_rounds"]
    return rounds


def test_must_fix_is_a_critical_or_a_major_evidence_issue() -> None:
    def review(*issues: tuple[str, str]) -> SectionReview:
        return SectionReview(ok_to_keep=False, issues=[ReviewIssue(type=t, severity=s) for t, s in issues])

    assert review(("coverage", "critical")).must_fix
    assert review(("Grounding", "major")).must_fix and review(("citation", "major")).must_fix
    assert not review(("coverage", "major"), ("redundancy", "major"), ("grounding", "minor")).must_fix
    assert review(("coverage", "major")).needs_revision


def test_round_two_only_for_what_must_not_stay_unless_extended(tmp_path: Path) -> None:
    """The fake verifier leaves a major coverage issue open after round 1 for
    some leaves: the default loop stops there, `--extended-reviews` (the
    project setting) revises them once more."""
    default = api_run(make_work_dir(tmp_path, name="default"), FakeLLM(), outline="generate")
    assert default.exit_code == 0, default.text
    assert set(_rounds(default).values()) == {1}
    extended = api_run(make_work_dir(tmp_path, name="extended"), FakeLLM(), outline="generate", extra=["--extended-reviews"])
    assert extended.exit_code == 0, extended.text
    assert set(_rounds(extended).values()) == {1, 2} and _rounds(extended).keys() == _rounds(default).keys()
    # The default run's review cards show the issue still open; the extended run fixed it.
    left_open = [k for k, n in _rounds(extended).items() if n == 2]
    data = json.loads((default.out_dir / "section_reviews" / f"{left_open[0]}_revised.json").read_text(encoding="utf-8"))
    assert [(i["type"], i["severity"]) for i in data["issues"] if not i["type"].startswith("consistency")] == [("coverage", "major")]
    assert "Still open after the revision" in data["issues"][0]["required_fix"] and data["ok_to_keep"] is False

    # A major grounding issue left open gets round two by default (the round fixed the rest, so it
    # is not graver than its text before and stays).
    def verifier(call):
        out = responders.respond(call)
        if "(revised)" in call.prompt and call.prompt.count("(revised)") == 1:
            out["checks"] = [{**check, "fixed": True, "quote": "", "note": ""} for check in out["checks"]]
            out["new_issues"] = [{"type": "grounding", "severity": "major", "description": "Unsupported figure.", "required_fix": "Cite it."}]
        return out

    grounded = api_run(make_work_dir(tmp_path, name="grounding"), FakeLLM(overrides={"SectionVerification": verifier}), outline="generate")
    assert grounded.exit_code == 0, grounded.text
    assert set(_rounds(grounded).values()) == {2}


def test_the_loop_verifies_revisions_and_review_files_show_only_open_issues(tmp_path: Path) -> None:
    work = make_work_dir(tmp_path)
    fake = FakeLLM()
    run = api_run(work, fake, outline="generate", extra=["--extended-reviews"])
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
    rounds = _rounds(run)
    assert set(rounds.values()) == {1, 2}
    for key in rounds:
        data = json.loads((run.out_dir / "section_reviews" / f"{key}_revised.json").read_text(encoding="utf-8"))
        # The fake verifier fixes everything in the end: the cards show nothing that was fixed.
        assert [i for i in data["issues"] if not i["type"].startswith("consistency")] == []
        assert data["ok_to_keep"] is True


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


def test_a_serious_problem_the_revision_introduced_earns_another_round(tmp_path: Path) -> None:
    def verifier(call):
        out = responders.respond(call)
        if call.prompt.count("(revised)") == 1:
            out["new_issues"] = [{"type": "redundancy", "severity": "major", "description": "Paragraph 2 repeats paragraph 1.",
                                  "required_fix": "Delete it.", "quote": "", "replace_from": "", "replace_to": ""}]
        return out

    fake = FakeLLM(overrides={"SectionVerification": verifier})
    # A major redundancy issue: another round only with Extended reviews (a grounding one gets it anyway).
    run = api_run(make_work_dir(tmp_path), fake, outline="generate", extra=["--extended-reviews"])
    assert run.exit_code == 0, run.text
    rounds = _rounds(run)
    assert rounds and set(rounds.values()) == {2}


def test_the_reviewer_has_its_own_reasoning_effort(tmp_path: Path) -> None:
    fake = FakeLLM()
    run = api_run(make_work_dir(tmp_path), fake, outline="generate", extra=["--extended-reviews"])
    assert run.exit_code == 0, run.text
    assert {c.body.get("reasoning_effort") for c in fake.chat_calls("SectionReview")} == {None}

    work = make_work_dir(tmp_path, name="effort")
    argv, env = api_argv(work, outline="generate")
    env = {**env, **engine_env(tmp_path), "AUTOGENBOOK_LLM_REASONING_EFFORT": "none", "AUTOGENBOOK_REVIEWER_REASONING_EFFORT": "medium"}
    fake = FakeLLM()
    run = run_cli(argv[2:] + ["--extended-reviews"], fake=fake, env=env)
    assert run.exit_code == 0, run.text
    efforts = {name: {c.body.get("reasoning_effort") for c in fake.chat_calls(name)} for name in
               ("SectionReview", "SectionVerification", "SectionDraft", "SectionRevision")}
    assert efforts == {"SectionReview": {"medium"}, "SectionVerification": {"medium"}, "SectionDraft": {"none"}, "SectionRevision": {"none"}}
    assert run.run_meta()["config"]["reviewer_reasoning_effort"] == "medium"
    # `none` for the reviewer overrides a global effort, like any other value.
    fake = FakeLLM()
    env = {**env, "AUTOGENBOOK_LLM_REASONING_EFFORT": "low", "AUTOGENBOOK_REVIEWER_REASONING_EFFORT": "none"}
    run = run_cli(argv[2:], fake=fake, env=env)
    assert run.exit_code == 0, run.text
    assert {c.body.get("reasoning_effort") for c in fake.chat_calls("SectionReview")} == {"none"}
    assert {c.body.get("reasoning_effort") for c in fake.chat_calls("SectionDraft")} == {"low"}


def _short_draft(call) -> dict:  # noqa: ANN001 - FakeCall
    """A draft far below its length target, so the length adjustment runs."""
    draft = responders.respond(call)
    draft["body_markdown"] = draft["body_markdown"].split("\n\n")[0]
    return draft


def _efforts(fake: FakeLLM) -> dict[str, set[Any]]:
    efforts: dict[str, set[Any]] = {}
    for call in fake.chat_calls():
        efforts.setdefault(call.schema_name or "(text)", set()).add(call.body.get("reasoning_effort"))
    return efforts


def test_the_writer_has_its_own_reasoning_effort(tmp_path: Path) -> None:
    """AUTOGENBOOK_WRITER_REASONING_EFFORT reaches the requests that write a section's text (the draft,
    the revision, the length adjustment, the targeted revision) and nothing else; unset, the writer
    keeps the global effort."""
    argv, env = api_argv(make_work_dir(tmp_path, name="writer"), outline="generate")
    env = {**env, **engine_env(tmp_path), "AUTOGENBOOK_LLM_REASONING_EFFORT": "none", "AUTOGENBOOK_REVIEWER_REASONING_EFFORT": "low"}
    fake = FakeLLM(overrides={"SectionDraft": _short_draft})
    run = run_cli(argv[2:], fake=fake, env={**env, "AUTOGENBOOK_WRITER_REASONING_EFFORT": "medium"})
    assert run.exit_code == 0, run.text
    writing = {"SectionDraft", "SectionRevision", "LengthAdjustment"}
    efforts = _efforts(fake)
    assert {name: efforts.get(name) for name in writing} == {name: {"medium"} for name in writing}
    assert efforts["SectionReview"] == efforts["SectionVerification"] == {"low"}
    others = {name: values for name, values in efforts.items() if name not in writing | {"SectionReview", "SectionVerification"}}
    assert others and all(values == {"none"} for values in others.values()), others
    assert run.run_meta()["config"]["writer_reasoning_effort"] == "medium"
    # The targeted reviser (opt-in) is a writer too.
    fake = FakeLLM()
    argv, _ = api_argv(make_work_dir(tmp_path, name="writer-targeted"), outline="generate")
    run = run_cli(argv[2:], fake=fake, env={**env, "AUTOGENBOOK_REVISION_MODE": "targeted", "AUTOGENBOOK_WRITER_REASONING_EFFORT": "low"})
    assert run.exit_code == 0, run.text
    assert _efforts(fake)["TargetedRevision"] == {"low"}
    # Unset: the global effort, as before.
    fake = FakeLLM()
    argv, _ = api_argv(make_work_dir(tmp_path, name="writer-unset"), outline="generate")
    run = run_cli(argv[2:], fake=fake, env=env)
    assert run.exit_code == 0, run.text
    unset = _efforts(fake)
    assert unset["SectionDraft"] == unset["SectionRevision"] == {"none"}
    assert run.run_meta()["config"]["writer_reasoning_effort"] is None


def _runaway_once(seen: set[str]):
    """A SectionDraft responder whose first reply per section runs away (cut off at the cap, half a JSON)."""

    def respond(call):  # noqa: ANN001, ANN202 - FakeCall
        key = node_key_of(call.prompt) or ""
        if key not in seen:
            seen.add(key)
            return ChatReply(content='{"body_markdown": "' + "opakuje se " * 50, finish_reason="length")
        return responders.respond(call)

    return respond


def test_the_writer_cap_asks_a_cut_off_reply_again_at_the_fallback_effort(tmp_path: Path) -> None:
    """AUTOGENBOOK_WRITER_TOKEN_CAP_BASE (issue #475): the writing requests get max_tokens from the
    section's target words, and a reply cut off there is asked once more at the fallback effort - not
    sent back for a JSON repair."""
    argv, env = api_argv(make_work_dir(tmp_path, name="cap"), outline="generate")
    env = {**env, **engine_env(tmp_path), "AUTOGENBOOK_LLM_REASONING_EFFORT": "none", "AUTOGENBOOK_WRITER_REASONING_EFFORT": "low",
           "AUTOGENBOOK_WRITER_TOKEN_CAP_BASE": "1000", "AUTOGENBOOK_WRITER_TOKEN_CAP_PER_WORD": "2"}
    seen: set[str] = set()
    fake = FakeLLM(overrides={"SectionDraft": _runaway_once(seen)})
    run = run_cli(argv[2:], fake=fake, env=env)
    assert run.exit_code == 0, run.text
    drafts = fake.chat_calls("SectionDraft")
    assert seen and len(drafts) == 2 * len(seen)
    assert [c.body.get("reasoning_effort") for c in drafts].count("none") == len(seen)
    assert all(isinstance(c.body.get("max_tokens"), int) and c.body["max_tokens"] > 1000 for c in drafts)
    assert all(c.body.get("max_tokens") for c in fake.chat_calls("SectionRevision"))
    assert not fake.chat_calls("SectionReview") or all(not c.body.get("max_tokens") for c in fake.chat_calls("SectionReview"))
    assert not any("cannot be used" in str(c.messages[-1].get("content")) for c in drafts), "a cut-off draft must not be repaired"
    stats = run.run_meta()["stats"]["writer_cap"]
    assert stats["capped"] == stats["fell_back"] == len(seen) and stats["failed"] == 0
    # Off (the default): no max_tokens on the writer, and no writer_cap stats.
    fake = FakeLLM()
    argv, _ = api_argv(make_work_dir(tmp_path, name="cap-off"), outline="generate")
    run = run_cli(argv[2:], fake=fake, env={k: v for k, v in env.items() if "TOKEN_CAP" not in k})
    assert run.exit_code == 0, run.text
    assert not any(c.body.get("max_tokens") for c in fake.chat_calls("SectionDraft"))
    assert "writer_cap" not in run.run_meta()["stats"]


def test_the_writer_stops_a_whitespace_run_and_asks_again(tmp_path: Path) -> None:
    """AUTOGENBOOK_WRITER_WHITESPACE_RUN (issue #475): the writing requests are streamed, a reply that
    turns into a run of whitespace (a JSON string closed early) is aborted there and asked once more at
    the fallback effort; the other requests are not streamed."""
    seen: set[str] = set()

    def respond(call):  # noqa: ANN001, ANN202 - FakeCall
        key = node_key_of(call.prompt) or ""
        if key not in seen:
            seen.add(key)
            return '{"body_markdown": "Text \u201eKvantov\u00e1 mechanika." ' + "\t" * 400 + ',' + "\t" * 400
        return responders.respond(call)

    argv, env = api_argv(make_work_dir(tmp_path, name="ws"), outline="generate")
    env = {**env, **engine_env(tmp_path), "AUTOGENBOOK_LLM_REASONING_EFFORT": "none", "AUTOGENBOOK_WRITER_REASONING_EFFORT": "low",
           "AUTOGENBOOK_WRITER_WHITESPACE_RUN": "64"}
    fake = FakeLLM(overrides={"SectionDraft": respond})
    run = run_cli(argv[2:], fake=fake, env=env)
    assert run.exit_code == 0, run.text
    drafts = fake.chat_calls("SectionDraft")
    assert seen and len(drafts) == 2 * len(seen) and all(c.stream for c in drafts)
    assert [c.body.get("reasoning_effort") for c in drafts].count("none") == len(seen)
    assert not any(c.body.get("max_tokens") for c in drafts)  # no cap asked for
    assert not any(c.stream for c in fake.chat_calls("SectionReview"))
    stats = run.run_meta()["stats"]["writer_cap"]
    assert stats["whitespace"] == stats["fell_back"] == len(seen) and stats["capped"] == stats["failed"] == 0


def test_the_writer_plan_is_written_in_plain_text_and_given_to_the_draft(tmp_path: Path) -> None:
    """AUTOGENBOOK_WRITER_PLAN (issue #475, a prototype): one plain-text request per draft at the plan's
    effort, no JSON schema; its text ends the draft request's brief. Off: no such request."""
    argv, env = api_argv(make_work_dir(tmp_path, name="plan"), outline="generate")
    env = {**env, **engine_env(tmp_path), "AUTOGENBOOK_LLM_REASONING_EFFORT": "none", "AUTOGENBOOK_WRITER_PLAN": "1"}
    fake = FakeLLM(overrides={"(text)": lambda call: "1. Point one [kb_x]. 2. Worked example: 9 + 1 carries one."})
    run = run_cli(argv[2:], fake=fake, env=env)
    assert run.exit_code == 0, run.text
    plans = [c for c in fake.chat_calls() if c.schema_name is None and "Do not write the section" in c.system]
    drafts = fake.chat_calls("SectionDraft")
    assert plans and len(plans) == len(drafts)
    assert {c.body.get("reasoning_effort") for c in plans} == {"low"} and not any(c.response_format for c in plans)
    assert {c.body.get("reasoning_effort") for c in drafts} == {"none"}
    assert all("Your plan for this section" in str(c.messages[-1]["content"]) and "9 + 1 carries one" in str(c.messages[-1]["content"]) for c in drafts)
    fake = FakeLLM()
    argv, _ = api_argv(make_work_dir(tmp_path, name="plan-off"), outline="generate")
    run = run_cli(argv[2:], fake=fake, env={k: v for k, v in env.items() if k != "AUTOGENBOOK_WRITER_PLAN"})
    assert run.exit_code == 0, run.text
    assert not any("Do not write the section" in c.system for c in fake.chat_calls())
    assert not any("Your plan for this section" in str(c.messages[-1]["content"]) for c in fake.chat_calls("SectionDraft"))


def _targeted_run(tmp_path: Path, fake: FakeLLM, *, name: str = "targeted"):
    """A run with the opt-in targeted revision (AUTOGENBOOK_REVISION_MODE=targeted)."""
    argv, env = api_argv(make_work_dir(tmp_path, name=name), outline="generate")
    return run_cli(argv[2:], fake=fake, env={**env, **engine_env(tmp_path), "AUTOGENBOOK_REVISION_MODE": "targeted"})


def test_whole_rewrites_by_default_targeted_operations_on_request(tmp_path: Path) -> None:
    """The owner's decision after the #249 measurements: the whole rewrite is the default."""
    fake = FakeLLM()
    run = api_run(make_work_dir(tmp_path), fake, outline="generate")
    assert run.exit_code == 0, run.text
    assert not fake.chat_calls("TargetedRevision") and fake.chat_calls("SectionRevision")
    fake = FakeLLM()
    assert _targeted_run(tmp_path, fake).exit_code == 0
    assert fake.chat_calls("TargetedRevision")


def test_a_revision_that_restructures_most_of_a_section_is_a_whole_rewrite(tmp_path: Path) -> None:
    """Targeted operations touching more than FULL_REWRITE_SHARE of the paragraphs
    are dropped for one whole-text rewrite; AUTOGENBOOK_REVISION_MODE=full always rewrites."""

    def restructure(call):
        numbers = [int(n) for n in re.findall(r"(?m)^\[(\d+)\] ", call.prompt)]
        return {"operations": [{"op": "delete", "p": n} for n in numbers[1:]], "summary": "s", "changes_made": []}

    fake = FakeLLM(overrides={"TargetedRevision": restructure})
    run = _targeted_run(tmp_path, fake)
    assert run.exit_code == 0, run.text
    targeted = {node_key_of(c.prompt) for c in fake.chat_calls("TargetedRevision")}
    full = {node_key_of(c.prompt) for c in fake.chat_calls("SectionRevision") if "do not add new ones" not in c.user}
    assert targeted and targeted == full  # every loop revision fell back
    logs = [json.loads(p.read_text(encoding="utf-8")) for p in (run.out_dir / ".kb_cache" / "engine" / "versions").glob("*.json")]
    reports = [e["operations"] for log in logs for e in log["texts"].values() if e.get("operations")]
    assert reports and all(r["fallback"] == "full_rewrite" and r["changed_share"] > 0.35 for r in reports)

    work = make_work_dir(tmp_path, name="full")
    argv, env = api_argv(work, outline="generate")
    fake = FakeLLM()
    run = run_cli(argv[2:], fake=fake, env={**env, **engine_env(tmp_path), "AUTOGENBOOK_REVISION_MODE": "full"})
    assert run.exit_code == 0, run.text
    assert not fake.chat_calls("TargetedRevision") and fake.chat_calls("SectionRevision")


def test_a_targeted_revision_where_nothing_applies_is_redone_whole(tmp_path: Path) -> None:
    fake = FakeLLM(overrides={"TargetedRevision": lambda call: {"operations": [], "summary": "", "changes_made": []}})
    run = _targeted_run(tmp_path, fake)
    assert run.exit_code == 0, run.text
    targeted = {node_key_of(c.prompt) for c in fake.chat_calls("TargetedRevision")}
    full = {node_key_of(c.prompt) for c in fake.chat_calls("SectionRevision") if "do not add new ones" not in c.user}
    assert targeted and targeted == full
    logs = [json.loads(p.read_text(encoding="utf-8")) for p in (run.out_dir / ".kb_cache" / "engine" / "versions").glob("*.json")]
    assert {e["operations"]["fallback"] for log in logs for e in log["texts"].values() if e.get("operations")} == {"nothing_applied"}


def test_a_revision_keeps_a_placed_figure_unless_the_review_asks_to_remove_it() -> None:
    """Issue #264: a whole rewrite dropped the only figure of a section."""
    from engine.pipeline.book import _keep_figures

    before = "Intro.\n\nAs [fig:fig_a_1] shows, code is small.\n\n![ML code is a small fraction](fig:fig_a_1)\n\nEnd."
    rewritten = "Intro, revised.\n\nAs [fig:fig_a_1] shows, the code is a small part.\n\nEnd, revised."
    kept = _keep_figures(before, rewritten, SectionReview(ok_to_keep=False, issues=[ReviewIssue(severity="major", description="Unsupported.")]))
    assert kept == "Intro, revised.\n\nAs [fig:fig_a_1] shows, the code is a small part.\n\n![ML code is a small fraction](fig:fig_a_1)\n\nEnd, revised."
    # Without a reference it goes to the end; with a review asking for its removal it stays out.
    assert _keep_figures(before, "Only text.", SectionReview()).endswith("![ML code is a small fraction](fig:fig_a_1)")
    asked = SectionReview(ok_to_keep=False, issues=[ReviewIssue(
        type="coherence", severity="major", description="The figure fig_a_1 does not belong here.", required_fix="Remove the figure.")])
    assert _keep_figures(before, rewritten, asked) == rewritten


def test_a_whole_rewrite_that_drops_a_figure_gets_it_back(tmp_path: Path, monkeypatch) -> None:
    import figure_fixtures as fx
    import responders as fake

    fx.every_figure_fits(monkeypatch)
    work = make_work_dir(tmp_path, with_kb=False)
    (work / "kb" / "src1").mkdir(parents=True)
    fx.make_pdf(work / "kb" / "src1" / "report.pdf")
    fx.make_image(work / "kb" / "src1" / "service-blueprint.png")

    def drop_figures(call):
        out = fake.respond(call)
        out["body_markdown"] = re.sub(r"!\[[^\]]*\]\(fig:[^)]*\)", "", out["body_markdown"])
        return out

    # Every loop revision is a whole rewrite (the default), which drops the figures.
    def reject_all(call):  # every section is revised
        out = fake.section_review(call)
        out["ok_to_keep"] = False
        out["issues"][0]["severity"] = "major"
        return out

    fake_llm = FakeLLM(overrides={"SectionReview": reject_all, "SectionRevision": drop_figures})
    run = api_run(work, fake_llm, outline="generate", extra=["--extended-reviews"])
    assert run.exit_code == 0, run.text
    from engine.figures.markers import placed_ids

    logs = [json.loads(p.read_text(encoding="utf-8")) for p in (run.out_dir / ".kb_cache" / "engine" / "versions").glob("*.json")]
    with_figures = [log for log in logs if placed_ids(log["texts"]["draft"]["body"]) and "round1" in log["texts"]]
    assert with_figures, "the fake drafts place no figure in a revised section: the test proves nothing"
    for log in with_figures:
        for label, entry in log["texts"].items():
            assert set(placed_ids(log["texts"]["draft"]["body"])) <= set(placed_ids(entry["body"])), label


def test_a_round_records_the_text_before_and_after_and_each_issues_outcome() -> None:
    """Issue #310: what the web app shows as "what the review changed"."""
    from engine.pipeline.rounds import round_record

    after = "The engine was planned. For instance, a table of squares. It is important to say more."
    verification = SectionVerification(
        checks=[IssueCheck(id=1, fixed=True), IssueCheck(id=2, fixed=False, quote="For instance", note="No source.")],
        new_issues=[
            ReviewIssue(type="redundancy", severity="major", description="Repeats.", quote="It is important"),
            ReviewIssue(type="style", severity="minor", description="A nit."),
        ],
    )
    record = round_record(1, BODY, after, "Dropped the date.", _review(), verification)
    assert record["round"] == 1 and record["before"] == BODY and record["after"] == after
    assert [(i["number"], i["outcome"]) for i in record["issues"]] == [(1, "fixed"), (2, "open"), (3, "unchecked")]
    first, second, third = record["issues"]
    assert BODY[first["start"]:first["end"]] == "In 1820"
    assert second["start"] is None and second["note"] == "No source."
    assert after[second["open_start"]:second["open_end"]] == "For instance"
    assert third["open_quote"] == "" and third["open_start"] is None
    # Only the serious new problems, placed in the revised text.
    assert [(i["type"], after[i["start"]:i["end"]]) for i in record["new_issues"]] == [("redundancy", "It is important")]


def test_section_revisions_hold_every_round_of_the_loop(tmp_path: Path) -> None:
    run = api_run(make_work_dir(tmp_path), FakeLLM(), outline="generate", extra=["--extended-reviews"])
    assert run.exit_code == 0, run.text
    rounds = _rounds(run)
    assert rounds
    for key, count in rounds.items():
        data = json.loads((run.out_dir / "section_revisions" / f"{key}.json").read_text(encoding="utf-8"))
        assert data["version"] == 1 and [r["round"] for r in data["rounds"]] == list(range(1, count + 1))
        for previous, current in zip(data["rounds"], data["rounds"][1:]):
            assert current["before"] == previous["after"]
        assert all(r["before"] != r["after"] for r in data["rounds"])
        assert all(i["outcome"] in {"fixed", "open", "unchecked"} for r in data["rounds"] for i in r["issues"])
        # The fake verifier fixes everything in the end.
        assert all(i["outcome"] == "fixed" for i in data["rounds"][-1]["issues"])
    # A leaf the loop kept as drafted has no file.
    revised = {p.stem for p in (run.out_dir / "section_revisions").glob("*.json")}
    assert revised == set(rounds)


def test_the_round_log_redoes_a_round_and_forgets_rounds_a_resume_redoes(tmp_path: Path) -> None:
    from engine.pipeline.rounds import RoundLog

    log = RoundLog(tmp_path / "section_revisions")
    for number in (1, 2):
        log.record("1-1", {"round": number, "before": str(number), "after": str(number + 1)})
    log.record("1-1", {"round": 2, "before": "2", "after": "redone"})
    assert [(r["round"], r["after"]) for r in log.rounds("1-1")] == [(1, "2"), (2, "redone")]
    log.drop_after("1-1", 1)
    assert [r["round"] for r in log.rounds("1-1")] == [1]
    log.drop_after("1-1", 0)
    assert not log.path("1-1").exists()
    log.reset("1-1")  # nothing to remove: fine


INVENTED = "kb_report_ab12cd34_page_3_1"  # the example key of `common/citations`


def _inventing_reviser(call):
    out = responders.respond(call)
    out["body_markdown"] = out["body_markdown"].rstrip() + f" As the report shows [{INVENTED}]."
    return out


def _revisions(run) -> dict[str, list[dict]]:
    return {
        path.stem: json.loads(path.read_text(encoding="utf-8"))["rounds"]
        for path in (run.out_dir / "section_revisions").glob("*.json")
    }


def test_a_key_the_reviser_invents_never_reaches_the_text(tmp_path: Path) -> None:
    """Issue #319: with no sources, the reviser copied the prompt's example key into the text;
    the verifier flagged it, but the round's text kept it until the section was written. The
    revision is now held to the writer's rule at once: the key is removed before the verifier
    sees the text, the verifier is told, and the rounds say what was removed."""
    for with_kb in (False, True):
        fake = FakeLLM(overrides={"SectionRevision": _inventing_reviser})
        run = api_run(make_work_dir(tmp_path, name=f"kb{with_kb}", with_kb=with_kb), fake, outline="generate")
        assert run.exit_code == 0, run.text
        revisions = _revisions(run)
        assert revisions
        for key, rounds in revisions.items():
            for entry in rounds:
                assert INVENTED not in entry["after"] and entry["dropped_citations"] == [INVENTED]
                assert entry["kept"] is True
            assert INVENTED not in (run.out_dir / "sections" / f"{key}.md").read_text(encoding="utf-8")
            review = json.loads((run.out_dir / "section_reviews" / f"{key}_revised.json").read_text(encoding="utf-8"))
            # Nothing left to remove when the section is written: no card about an unknown key.
            assert not any("not in the knowledge base" in i["description"] for i in review["issues"])
        verifications = [c for c in fake.chat_calls("SectionVerification")]
        assert verifications and all(
            f"not in the knowledge base ({INVENTED})" in c.user and "have no citation now" in c.user for c in verifications
        )
        assert "the revision cited 1 key(s) that are not in the knowledge base; removed: " + INVENTED in run.text


def _undoing_verifier(rounds_to_undo: int = 1):
    """Round n <= `rounds_to_undo` of every leaf fixes nothing and introduces a critical problem."""
    seen: dict[str | None, int] = {}

    def verifier(call):
        out = responders.respond(call)
        key = node_key_of(call.prompt)
        seen[key] = seen.get(key, 0) + 1
        if seen[key] <= rounds_to_undo:
            out["checks"] = [{**check, "fixed": False, "quote": "", "note": "Still there."} for check in out["checks"]]
            out["new_issues"] = [{"type": "grounding", "severity": "critical", "description": "Invented figure.",
                                  "required_fix": "Remove it.", "quote": "", "replace_from": "", "replace_to": ""}]
        return out

    return verifier


def test_a_round_that_leaves_the_section_worse_is_undone_and_redone_knowing_why(tmp_path: Path) -> None:
    """Issue #319: a round that fixed none of its serious issues and introduced a serious problem
    does not replace the text. The rounds still show what the reviser wrote (`after`) and that it
    was not kept; the next round starts from the text before it, answers the same review and is
    told what the undone attempt introduced."""
    fake = FakeLLM(overrides={"SectionVerification": _undoing_verifier()})
    run = api_run(make_work_dir(tmp_path), fake, outline="generate", extra=["--extended-reviews"])
    assert run.exit_code == 0, run.text
    revisions = _revisions(run)
    assert revisions
    for key, rounds in revisions.items():
        first, second = rounds  # extended reviews: the undone round's review earns round 2
        assert first["kept"] is False and "(revised)" in first["after"] and "(revised)" not in first["before"]
        assert [i["type"] for i in first["new_issues"]] == ["grounding"]
        assert second["before"] == first["before"] and second["kept"] is True
        assert [i["description"] for i in second["issues"]] == [i["description"] for i in first["issues"]]
        # The version log pairs what round 1 wrote with the verifier's review of it, and says it was undone.
        versions = json.loads((run.out_dir / ".kb_cache" / "engine" / "versions" / f"{key}.json").read_text(encoding="utf-8"))
        assert versions["texts"]["round1"]["kept"] is False and versions["texts"]["round2"]["kept"] is True
        assert "(revised)" in versions["texts"]["round1"]["body"]
        assert any(i["description"] == "Invented figure." for i in versions["texts"]["round1"]["review"]["issues"])
    redos = [c for c in fake.chat_calls("SectionRevision") if "an_earlier_revision_was_undone_for_introducing" in c.user]
    assert len(redos) == len(revisions) and all("Invented figure." in c.user for c in redos)
    assert "fixed none of its serious issues and introduced 1 serious problem(s); kept the text before it" in run.text


def test_an_undone_last_round_leaves_the_text_and_review_it_found(tmp_path: Path) -> None:
    """The default loop gives no second round for the fake review's coverage issue: the section
    ends with the text and the review from before the undone round."""
    run = api_run(make_work_dir(tmp_path), FakeLLM(overrides={"SectionVerification": _undoing_verifier()}), outline="generate")
    assert run.exit_code == 0, run.text
    revisions = _revisions(run)
    assert revisions
    for key, rounds in revisions.items():
        (only,) = rounds
        assert only["kept"] is False
        assert "(revised)" not in (run.out_dir / "sections" / f"{key}.md").read_text(encoding="utf-8")
        review = json.loads((run.out_dir / "section_reviews" / f"{key}.json").read_text(encoding="utf-8"))
        revised = json.loads((run.out_dir / "section_reviews" / f"{key}_revised.json").read_text(encoding="utf-8"))
        assert [i["description"] for i in revised["issues"] if not i["type"].startswith("consistency")] == [
            i["description"] for i in review["issues"]
        ]
        assert revised["revision_rounds"] == 1


def test_a_round_that_fixed_a_serious_issue_is_kept_even_if_it_broke_something() -> None:
    from engine.pipeline.rounds import made_worse

    previous = SectionReview(ok_to_keep=False, issues=[
        ReviewIssue(type="coverage", severity="major", description="a"),
        ReviewIssue(type="coverage", severity="major", description="b"),
    ])
    broke = ReviewIssue(type="grounding", severity="critical", description="Invented figure.", quote="")
    old = ReviewIssue(type="grounding", severity="critical", description="Old claim.", quote="In 1820")
    one_fixed = SectionVerification(checks=[IssueCheck(id=1, fixed=True), IssueCheck(id=2, fixed=False)], new_issues=[broke])
    assert made_worse(previous, one_fixed, BODY) == []
    none_fixed = SectionVerification(checks=[IssueCheck(id=1, fixed=False)], new_issues=[broke, old])
    # "In 1820" is in the text before the round: the verifier's "new" issue is an old one.
    assert made_worse(previous, none_fixed, BODY) == [broke]
    # A sentence the round edited (a date changed) is the round's problem, not an old one.
    edited = ReviewIssue(type="grounding", severity="critical", description="Wrong date.", quote="In 1830 the engine was planned.")
    assert made_worse(previous, SectionVerification(checks=[], new_issues=[edited]), BODY) == [edited]
    minor_only = SectionVerification(checks=[], new_issues=[ReviewIssue(type="style", severity="minor", description="x")])
    assert made_worse(previous, minor_only, BODY) == []


def test_a_revision_that_is_not_taken_drops_nothing(tmp_path: Path) -> None:
    """A revision made only of an invented citation is empty once it is removed: the text is not
    replaced, so nothing was removed from it and the verifier is told nothing about it."""
    def reviser(call):
        out = responders.respond(call)
        out["body_markdown"] = f"[{INVENTED}]"
        return out

    fake = FakeLLM(overrides={"SectionRevision": reviser})
    run = api_run(make_work_dir(tmp_path), fake, outline="generate")
    assert run.exit_code == 0, run.text
    for rounds in _revisions(run).values():
        assert all(r["dropped_citations"] == [] and r["after"] == r["before"] for r in rounds)
    assert "not in the knowledge base; removed" not in run.text


def test_a_targeted_revision_cannot_invent_a_key_either(tmp_path: Path) -> None:
    def reviser(call):
        out = responders.respond(call)
        out["operations"][0]["text"] += f" As the report shows [{INVENTED}]."
        return out

    run = _targeted_run(tmp_path, FakeLLM(overrides={"TargetedRevision": reviser}))
    assert run.exit_code == 0, run.text
    revisions = _revisions(run)
    assert revisions
    for rounds in revisions.values():
        assert all(INVENTED not in r["after"] for r in rounds)
