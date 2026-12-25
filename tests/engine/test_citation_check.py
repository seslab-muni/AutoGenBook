"""The citation check in the review loop (issue #354): a citation whose
excerpt does not state its sentence is a review issue of its own type, the
revision answers it, the engine re-checks it, and the finished section never
carries one unflagged."""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path

from engine.agents.models import IssueCheck, ReviewIssue, SectionReview, SectionVerification
from engine.assemble.citations import CitationIndex, Reference
from engine.config import LLMSettings
from engine.events import MemorySink
from engine.llm.client import LLMClient
from engine.llm.usage import UsageLedger
from engine.pipeline.support import (
    UNSUPPORTED_CITATION, Checked, Finding, SupportCheck, cited_sentences, reconcile_support, replace_support_issues, with_support_issues,
)
from fake_llm import FakeLLM
from helpers import api_argv, api_run, engine_env, make_work_dir, run_cli
import responders
from responders import UNSUPPORTED_MARK

SRC = "kb_babbage_ab12cd34"
K1, K2 = f"{SRC}_page_3_1", f"{SRC}_page_4_1"
BODY = f"The mill did the arithmetic [{K1}]. The store held {UNSUPPORTED_MARK} numbers [{K2}]. Nothing else."
CONTEXT = (
    f'[RID:a] kind=kb source="babbage.md" loc="page 3" score=0.50 cite_key="{K1}"\nThe mill did the arithmetic.\n\n'
    f'[RID:b] kind=kb source="babbage.md" loc="page 4" score=0.40 cite_key="{K2}"\nThe store held numbers.'
)


def _index() -> CitationIndex:
    index = CitationIndex()
    for key, loc in ((K1, "page 3, chunk 1"), (K2, "page 4, chunk 1")):
        index.add(Reference(key=key, kind="kb", source_path="/kb/babbage.md", loc=loc))
    return index


def _finding(body: str, n: int, key: str) -> Finding:
    return Finding(cited_sentences(body, _index())[n], (key,), ("The excerpt is about something else.",))


def _client(fake: FakeLLM) -> LLMClient:
    settings = LLMSettings(base_url="http://fake.local/v1", api_key="k", model="main", mini_model="mini")
    return LLMClient(settings, ledger=UsageLedger(None), sink=MemorySink(), concurrency=2, transport=fake.transport())


def test_the_check_judges_each_pair_once_and_groups_findings_by_sentence() -> None:
    fake = FakeLLM()
    check = SupportCheck()

    async def go() -> tuple[Checked, Checked]:
        llm = _client(fake)
        try:
            first = await check.unsupported(BODY, CONTEXT, _index(), None, llm=llm, node_key="1")
            again = await check.unsupported(BODY + "\n\nA new paragraph without citations.", CONTEXT, _index(), None, llm=llm)
            return first, again
        finally:
            await llm.aclose()

    first, again = asyncio.run(go())
    assert [(f.sentence.text, f.keys) for f in first.findings] == [(f"The store held {UNSUPPORTED_MARK} numbers.", (K2,))]
    assert [f.keys for f in again.findings] == [(K2,)]
    assert len(fake.chat_calls("CitationSupport")) == 1  # the second check had nothing new to ask
    assert check.stats == {"requests": 1, "judged": 2, "unsupported": 1, "no_verdict": 0, "flagged": 0}


def test_a_pair_without_a_verdict_is_asked_about_again() -> None:
    answers = iter([{"verdicts": []}, {"verdicts": [{"claim": 1, "excerpt": "E1", "verdict": "unsupported", "reason": "No."}]}])
    fake = FakeLLM(overrides={"CitationSupport": lambda call: next(answers)})
    check = SupportCheck()
    body = f"The store held numbers [{K2}]."

    async def go() -> tuple[Checked, Checked]:
        llm = _client(fake)
        try:
            return (await check.unsupported(body, CONTEXT, _index(), None, llm=llm),
                    await check.unsupported(body, CONTEXT, _index(), None, llm=llm))
        finally:
            await llm.aclose()

    first, second = asyncio.run(go())
    assert first.findings == [] and [f.keys for f in second.findings] == [(K2,)]
    assert check.stats["no_verdict"] == 1 and check.stats["requests"] == 2


def test_a_finding_becomes_an_issue_unless_the_reviewer_raised_one_on_the_sentence() -> None:
    finding = _finding(BODY, 1, K2)
    review = with_support_issues(SectionReview(issues=[], retrieval_queries=["a", "b"]), [finding], BODY, _index())
    [issue] = review.issues
    assert issue.type == UNSUPPORTED_CITATION and issue.severity == "major" and not review.ok_to_keep
    assert issue.quote == f"The store held {UNSUPPORTED_MARK} numbers [{K2}]."
    assert issue.description.startswith("The cited excerpt (babbage.md, page 4) does not state this sentence. The excerpt is about")
    assert review.must_fix  # a major citation issue earns a second round by default
    assert review.retrieval_queries == [finding.sentence.text, "a", "b"]  # evidence the revision may cite

    grounding = ReviewIssue(type="grounding", severity="major", description="No source.", quote="The store held")
    already = SectionReview(ok_to_keep=False, issues=[grounding])
    assert with_support_issues(already, [finding], BODY, _index()) == already


def test_the_re_check_decides_the_citation_issues_of_a_round() -> None:
    previous = with_support_issues(SectionReview(), [_finding(BODY, 1, K2)], BODY, _index())
    previous = previous.model_copy(update={"issues": [ReviewIssue(type="coverage", severity="major"), *previous.issues]})
    llm_says = SectionVerification(checks=[IssueCheck(id=1, fixed=True), IssueCheck(id=2, fixed=True)])

    # The revision removed the citation: fixed, whatever else is in the text.
    removed = f"The mill did the arithmetic [{K1}]. The store held numbers. Nothing else."
    out = reconcile_support(previous, llm_says, Checked([], []), removed, _index())
    assert [c.fixed for c in out.checks] == [True, True] and out.new_issues == []

    # It kept the sentence and its key: still open, whatever the verifier said; and the
    # first sentence, now unsupported too, is a new issue the round made.
    kept = BODY
    out = reconcile_support(previous, llm_says, Checked([_finding(kept, 0, K1), _finding(kept, 1, K2)], []), kept, _index())
    assert [(c.id, c.fixed) for c in out.checks] == [(1, True), (2, False)]
    assert out.checks[1].quote == f"The store held {UNSUPPORTED_MARK} numbers [{K2}]." and out.checks[1].note
    assert [(i.type, i.quote) for i in out.new_issues] == [(UNSUPPORTED_CITATION, f"The mill did the arithmetic [{K1}].")]
    review = out.to_review(previous, kept)
    assert [i.type for i in review.issues] == [UNSUPPORTED_CITATION, UNSUPPORTED_CITATION] and not review.ok_to_keep
    # The open sentences lead the next round's retrieval.
    assert out.retrieval_queries[:2] == [f"The store held {UNSUPPORTED_MARK} numbers.", "The mill did the arithmetic."]

    # The revision reworded the sentence (a number changed) and kept its key: still open, not "fixed".
    reworded = f"The mill did the arithmetic [{K1}]. The store held {UNSUPPORTED_MARK} 1000 numbers [{K2}]. Nothing else."
    llm_open = SectionVerification(checks=[IssueCheck(id=1, fixed=True), IssueCheck(id=2, fixed=False)])
    out = reconcile_support(previous, llm_open, Checked([_finding(reworded, 1, K2)], []), reworded, _index())
    assert [(c.id, c.fixed) for c in out.checks] == [(1, True), (2, False)] and out.new_issues == []

    # The key became one the check cannot judge (a whole source): the verifier's verdict stands.
    whole = f"The mill did the arithmetic [{K1}]. The store held {UNSUPPORTED_MARK} numbers [kb_babbage_ab12cd34]. Nothing else."
    unjudged = cited_sentences(whole, _index())[1]
    out = reconcile_support(previous, llm_open, Checked([], [unjudged]), whole, _index())
    assert [(c.id, c.fixed) for c in out.checks] == [(1, True), (2, False)]


def test_the_final_text_replaces_the_checks_earlier_issues() -> None:
    finding = _finding(BODY, 1, K2)
    old = {"ok_to_keep": False, "issues": [
        {"type": "coverage", "severity": "minor", "description": "x"},
        {"type": UNSUPPORTED_CITATION, "severity": "major", "description": "old", "quote": "gone"},
    ], "revision_rounds": 1}
    updated, open_ = replace_support_issues(old, [finding], BODY, _index())
    assert [i["type"] for i in updated["issues"]] == ["coverage", UNSUPPORTED_CITATION] and open_ == 1
    assert updated["issues"][1]["quote"].startswith("The store held") and updated["ok_to_keep"] is False
    cleared, open_ = replace_support_issues(old, [], BODY, _index())
    assert [i["type"] for i in cleared["issues"]] == ["coverage"] and open_ == 0
    assert cleared["ok_to_keep"] is True  # a revised review with nothing serious left
    draft = {k: v for k, v in old.items() if k != "revision_rounds"}
    assert replace_support_issues(draft, [], BODY, _index())[0]["ok_to_keep"] is False  # the reviewer's verdict stays
    assert replace_support_issues({"ok_to_keep": True, "issues": []}, [], BODY, _index()) == ({"ok_to_keep": True, "issues": []}, 0)


# ------------------------------------------------------------- end to end
def _citing_draft(call):
    """The fake writer's draft, with one cited sentence no excerpt states in section 1-2-1."""
    out = responders.respond(call)
    if responders.node_key_of(call.prompt) == "1-2-1":
        body = out["body_markdown"]
        out["body_markdown"] = re.sub(r" \[(kb_[^\]]+)\]\.", rf" and {UNSUPPORTED_MARK} it ran on steam [\1].", body, count=1)
    return out


def _reviews(run, key: str) -> dict:
    path = run.out_dir / "section_reviews" / f"{key}_revised.json"
    return json.loads(path.read_text(encoding="utf-8"))


def test_an_unsupported_citation_is_flagged_revised_and_re_checked(tmp_path: Path) -> None:
    fake = FakeLLM(overrides={"SectionDraft": _citing_draft})
    run = api_run(make_work_dir(tmp_path, name="on"), fake, outline="generate")
    assert run.exit_code == 0, run.text
    draft_review = json.loads((run.out_dir / "section_reviews" / "1-2-1.json").read_text(encoding="utf-8"))
    [issue] = [i for i in draft_review["issues"] if i["type"] == UNSUPPORTED_CITATION]
    assert UNSUPPORTED_MARK in issue["quote"] and draft_review["ok_to_keep"] is False
    # The reviser was told; the fake one removes the citation, and the re-check finds it fixed.
    revisions = [c for c in fake.chat_calls("SectionRevision") if UNSUPPORTED_CITATION in c.user]
    assert revisions
    rounds = json.loads((run.out_dir / "section_revisions" / "1-2-1.json").read_text(encoding="utf-8"))["rounds"]
    [answered] = [i for i in rounds[0]["issues"] if i["type"] == UNSUPPORTED_CITATION]
    assert answered["outcome"] == "fixed"
    assert all(i["type"] != UNSUPPORTED_CITATION for i in _reviews(run, "1-2-1")["issues"])
    section = (run.out_dir / "sections" / "1-2-1.md").read_text(encoding="utf-8")
    assert not re.search(rf"{UNSUPPORTED_MARK}[^\n]*?\[kb_", section)
    meta = json.loads((run.out_dir / "run_meta.json").read_text(encoding="utf-8"))
    assert meta["stats"]["citation_support"]["requests"] >= 12 and meta["usage"]["by_label"]["book.citation_support"]["requests"] >= 12


def test_a_citation_the_revision_cannot_fix_stays_flagged_in_the_final_review(tmp_path: Path) -> None:
    def keep_citation(call):  # a reviser that keeps the sentence and its key
        prompt_body = responders._BODY_RE.findall(call.prompt)
        out = responders.respond(call)
        if prompt_body and UNSUPPORTED_MARK in prompt_body[-1]:
            out["body_markdown"] = prompt_body[-1].rstrip() + "\n\nFake generated content (revised) with the example the review asked for."
        return out

    fake = FakeLLM(overrides={"SectionDraft": _citing_draft, "SectionRevision": keep_citation})
    run = api_run(make_work_dir(tmp_path), fake, outline="generate")
    assert run.exit_code == 0, run.text
    final = _reviews(run, "1-2-1")
    [issue] = [i for i in final["issues"] if i["type"] == UNSUPPORTED_CITATION]
    section = (run.out_dir / "sections" / "1-2-1.md").read_text(encoding="utf-8")
    assert issue["start"] is not None and section[issue["start"] : issue["end"]] == issue["quote"]
    assert final["ok_to_keep"] is False and final["revision_rounds"] == 2  # a major citation issue earns round two
    assert "flagged for review" in run.text


def test_the_check_can_be_switched_off(tmp_path: Path) -> None:
    """Without the check (main before issue #354) nothing notices the citation:
    its key exists, so every other check passes."""
    fake = FakeLLM(overrides={"SectionDraft": _citing_draft})
    argv, env = api_argv(make_work_dir(tmp_path), outline="generate")
    run = run_cli(argv[2:], fake=fake, env={**env, **engine_env(tmp_path), "AUTOGENBOOK_CITATION_CHECK": "0"})
    assert run.exit_code == 0, run.text
    assert not fake.chat_calls("CitationSupport")
    review = json.loads((run.out_dir / "section_reviews" / "1-2-1.json").read_text(encoding="utf-8"))
    assert all(i["type"] != UNSUPPORTED_CITATION for i in review["issues"])  # nothing notices it


def test_a_failing_check_never_fails_the_section(tmp_path: Path) -> None:
    fake = FakeLLM(overrides={"SectionDraft": _citing_draft, "CitationSupport": lambda call: {"verdicts": "not a list"}})
    run = api_run(make_work_dir(tmp_path), fake, outline="generate")
    assert run.exit_code == 0, run.text
    assert "the citation check failed; citations not checked" in run.text
    assert (run.out_dir / "sections" / "1-2-1.md").exists()
    review = json.loads((run.out_dir / "section_reviews" / "1-2-1.json").read_text(encoding="utf-8"))
    assert all(i["type"] != UNSUPPORTED_CITATION for i in review["issues"])
