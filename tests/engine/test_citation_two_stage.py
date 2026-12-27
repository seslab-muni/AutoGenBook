"""The two-stage citation check (issue #461): stage 1 decides `supported` and `unsupported`; only
its `partial` pairs go to stage 2, whose `unsupported` or `partial` is flagged (a `partial` as a
missing detail, with a card that names it), whose `supported` passes. Off, today's single-stage
check, where `partial` is a status of its own and flags nothing."""

from __future__ import annotations

import asyncio

import pytest

from engine.config import ConfigError, MODEL_DEFAULT_EFFORT, CitationCheckSettings, citation_check_settings_from_env
from engine.agents.models import SectionReview
from engine.pipeline.support import (
    DETAIL_FIX, REQUIRED_FIX, SupportCheck, citation_records, replace_support_issues, support_issue, with_support_issues,
)
from fake_llm import FakeLLM
from test_citation_check import CONTEXT, K1, K2, _client, _index

BODY = f"The mill did the arithmetic in 1834 [{K1}]. The store held numbers [{K2}]."
STAGE2 = "deepseek-v4.1-flash-thinking"


def _verdicts(*rows: tuple[int, str, str]) -> dict:
    return {"verdicts": [{"claim": c, "excerpt": "E1" if c == 1 else "E2", "verdict": v, "reason": r} for c, v, r in rows]}


def _fake(stage1: dict, stage2: list[dict]) -> FakeLLM:
    second = iter(stage2)
    return FakeLLM(overrides={"CitationSupport": lambda call: next(second) if call.model == STAGE2 else stage1})


def _run(check: SupportCheck, fake: FakeLLM, times: int = 1):
    async def go():
        llm = _client(fake)
        try:
            return [await check.unsupported(BODY, CONTEXT, _index(), None, llm=llm, node_key="1") for _ in range(times)]
        finally:
            await llm.aclose()

    return asyncio.run(go())


def _two_stage() -> SupportCheck:
    return SupportCheck(reasoning_effort="low", second_model=STAGE2, second_effort=MODEL_DEFAULT_EFFORT, second_max_tokens=8000)


def test_stage_two_decides_only_what_stage_one_calls_partial() -> None:
    stage1 = _verdicts((1, "partial", "No year."), (2, "supported", ""))
    fake = _fake(stage1, [_verdicts((1, "partial", "E1 says the mill did the arithmetic, but not that it was in 1834."))])
    check = _two_stage()
    [checked] = _run(check, fake)
    [finding] = checked.findings
    assert finding.keys == (K1,) and finding.detail
    first, second = fake.chat_calls("CitationSupport")
    assert first.model == "main" and first.body.get("reasoning_effort") == "low"
    # Stage 2 reads only the partial pair, and sends no effort: the thinking model's own.
    assert second.model == STAGE2 and "reasoning_effort" not in second.body and second.body.get("max_tokens") == 8000
    assert "Claim: The mill did the arithmetic in 1834." in second.messages[-1]["content"]
    assert "Claim: The store held numbers." not in second.messages[-1]["content"]
    issue = support_issue(finding, BODY, _index())
    assert issue.description == (
        "The cited excerpt (babbage.md, page 3) states the rest of this sentence, but not: "
        "E1 says the mill did the arithmetic, but not that it was in 1834."
    )
    assert issue.required_fix == DETAIL_FIX and issue.severity == "minor"  # the author's card: no round of its own
    assert check.stats["second_requests"] == 1 and check.stats["second_judged"] == 1 and check.stats["second_detail"] == 1
    # The record says flagged, and why: a missing detail.
    [mill, store] = citation_records(BODY, CONTEXT, _index(), None, check)
    assert mill["keys"][0]["verdict"] == "unsupported" and mill["keys"][0]["missing_detail"] is True
    assert store["keys"][0]["verdict"] == "supported" and "missing_detail" not in store["keys"][0]
    assert check.rule == {"model": None, "effort": "low", "second": {"model": STAGE2, "effort": "default"}}


def test_stage_two_passes_and_flags_and_a_missing_answer_is_asked_again() -> None:
    stage1 = _verdicts((1, "partial", "?"), (2, "partial", "?"))
    fake = _fake(stage1, [
        _verdicts((1, "supported", "")),  # the second pair gets no verdict in the first stage-2 answer
        _verdicts((1, "unsupported", "E2 is about the mill, not the store.")),
    ])
    check = _two_stage()
    first, second = _run(check, fake, times=2)
    assert first.findings == []  # passed, and the unanswered pair stays partial, not flagged
    [records_mill, records_store] = citation_records(BODY, CONTEXT, _index(), None, check)
    assert records_mill["keys"][0]["verdict"] == "supported"
    [finding] = second.findings
    assert finding.keys == (K2,) and not finding.detail
    assert support_issue(finding, BODY, _index()).required_fix == REQUIRED_FIX
    assert len(fake.chat_calls("CitationSupport")) == 3  # stage 1 once, stage 2 twice
    assert check.stats["second_no_verdict"] == 1 and check.stats["second_unsupported"] == 1


def test_the_single_stage_check_leaves_partial_unflagged() -> None:
    fake = _fake(_verdicts((1, "partial", "No year."), (2, "unsupported", "No.")), [])
    check = SupportCheck()
    [checked] = _run(check, fake)
    assert [f.keys for f in checked.findings] == [(K2,)]
    assert len(fake.chat_calls("CitationSupport")) == 1 and "second_requests" not in check.stats
    [mill, _store] = citation_records(BODY, CONTEXT, _index(), None, check)
    assert mill["keys"][0]["verdict"] == "partial"


def test_a_record_keeps_a_missing_detail_and_a_single_stage_partial_goes_to_stage_two() -> None:
    stage1 = _verdicts((1, "partial", "?"), (2, "supported", ""))
    fake = _fake(stage1, [_verdicts((1, "partial", "Not the year."))])
    check = _two_stage()
    _run(check, fake)
    record = {"citations": citation_records(BODY, CONTEXT, _index(), None, check)}
    again = _two_stage()
    assert again.remember(record, _index()) == 2
    fake2 = FakeLLM()
    [checked] = _run(again, fake2)
    assert [f.detail for f in checked.findings] == [True] and fake2.chat_calls("CitationSupport") == []
    # A record of the single-stage check: its `partial` is asked of stage 2 once, at the next check.
    legacy = {"citations": citation_records(BODY, CONTEXT, _index(), None, _single_stage_partial())}
    third = _two_stage()
    third.remember(legacy, _index())
    fake3 = _fake(stage1, [_verdicts((1, "supported", ""))])
    [checked] = _run(third, fake3)
    assert checked.findings == [] and [c.model for c in fake3.chat_calls("CitationSupport")] == [STAGE2]


def _single_stage_partial() -> SupportCheck:
    check = SupportCheck()
    _run(check, _fake(_verdicts((1, "partial", "No year."), (2, "supported", "")), []))
    return check


def test_settings_default_to_the_single_stage_check_and_switch_on() -> None:
    # Today's single-stage check at the global effort, unless a deployment turns the two stages on.
    assert citation_check_settings_from_env({}) == CitationCheckSettings(
        effort=None, two_stage=False, second_model=STAGE2, second_effort=MODEL_DEFAULT_EFFORT, second_max_tokens=8000,
    )
    today = SupportCheck.from_settings(citation_check_settings_from_env({}))
    assert today.second_model is None and today.reasoning_effort is None
    measured = citation_check_settings_from_env({"AUTOGENBOOK_CITATION_CHECK_TWO_STAGE": "1",
                                                 "AUTOGENBOOK_CITATION_CHECK_REASONING_EFFORT": "low"})
    two = SupportCheck.from_settings(measured)
    assert two.second_model == STAGE2 and two.reasoning_effort == "low" and two.second_max_tokens == 8000
    other = citation_check_settings_from_env({"AUTOGENBOOK_CITATION_CHECK_SECOND_MODEL": "glm-5.4",
                                              "AUTOGENBOOK_CITATION_CHECK_SECOND_REASONING_EFFORT": "none"})
    assert other.second_model == "glm-5.4" and other.second_effort == "none"
    with pytest.raises(ConfigError):
        citation_check_settings_from_env({"AUTOGENBOOK_CITATION_CHECK_REASONING_EFFORT": "default"})
    with pytest.raises(ConfigError):
        citation_check_settings_from_env({"AUTOGENBOOK_CITATION_CHECK_SECOND_REASONING_EFFORT": "max"})


def test_a_missing_detail_is_a_card_that_forces_no_round() -> None:
    """Issue #461: a stage-2 `partial` is a minor card - the review stays ok to keep, no second round
    is earned - while an `unsupported` finding still makes the section revise."""
    stage1 = _verdicts((1, "partial", "?"), (2, "partial", "?"))
    fake = _fake(stage1, [_verdicts((1, "partial", "Not the year."), (2, "unsupported", "Not about the store."))])
    check = _two_stage()
    [checked] = _run(check, fake)
    detail, unsupported = checked.findings
    assert detail.detail and not unsupported.detail
    clean = SectionReview(ok_to_keep=True, issues=[])
    only_detail = with_support_issues(clean, [detail], BODY, _index())
    assert only_detail.ok_to_keep and not only_detail.needs_revision and not only_detail.must_fix
    assert [i.severity for i in only_detail.issues] == ["minor"] and only_detail.retrieval_queries == []
    both = with_support_issues(clean, [detail, unsupported], BODY, _index())
    assert not both.ok_to_keep and both.must_fix and sorted(i.severity for i in both.issues) == ["major", "minor"]
    assert both.retrieval_queries == [unsupported.sentence.text]
    final, still_open, _uncited = replace_support_issues({"ok_to_keep": True, "issues": []}, checked, BODY, _index())
    assert final["ok_to_keep"] is False and still_open == 2
    from engine.pipeline.support import Checked
    final, still_open, _ = replace_support_issues({"ok_to_keep": True, "issues": []}, Checked([detail], []), BODY, _index())
    assert final["ok_to_keep"] is True and still_open == 1


def test_a_capped_or_failed_stage_two_leaves_its_pairs_partial_and_keeps_the_check() -> None:
    """A thinking model cut off at its token cap (or any stage-2 failure) gives no verdict: its pairs
    stay `partial`, unflagged, and stage 1's findings of the same check still stand."""
    from fake_llm import ChatReply

    stage1 = _verdicts((1, "partial", "?"), (2, "unsupported", "Not about the store."))
    calls = iter([ChatReply("", finish_reason="length"), _verdicts((1, "partial", "Not the year."))])
    fake = FakeLLM(overrides={"CitationSupport": lambda call: next(calls) if call.model == STAGE2 else stage1})
    check = _two_stage()
    first, second = _run(check, fake, times=2)
    assert [f.keys for f in first.findings] == [(K2,)]  # stage 1's unsupported, despite stage 2 failing
    assert check.stats["second_failed"] >= 1 and check.stats["second_no_verdict"] >= 1
    [mill, _store] = citation_records(BODY, CONTEXT, _index(), None, check)
    assert [sorted(f.keys) for f in second.findings] == [[K1], [K2]]  # asked again at the next check: a detail now
    assert mill["keys"][0]["missing_detail"] is True


def test_a_card_judged_again_as_the_other_kind_takes_that_kind() -> None:
    """Issue #461: across a round, a sentence that was unsupported and is now a missing detail gets a
    minor card (no second round for it); one that was a detail and is now unsupported, a major one."""
    from engine.agents.models import IssueCheck, SectionVerification
    from engine.pipeline.support import Checked, Finding, reconcile_support
    from test_citation_check import _finding

    unsupported = _finding(BODY, 0, K1)
    detail = Finding(unsupported.sentence, unsupported.keys, ("Not the year.",), detail=True)
    verdict = SectionVerification(checks=[IssueCheck(id=1, fixed=True)])
    was_major = with_support_issues(SectionReview(), [unsupported], BODY, _index())
    out = reconcile_support(was_major, verdict, Checked([detail], []), BODY, _index())
    review = out.to_review(was_major, BODY)
    assert not review.must_fix  # the old major card is closed; the detail is the author's minor card
    assert [c.fixed for c in out.checks] == [True]
    final, _open, _u = replace_support_issues(review.model_dump(), Checked([detail], []), BODY, _index())
    assert [(i["type"], i["severity"]) for i in final["issues"]] == [("unsupported_citation", "minor")]
    was_minor = with_support_issues(SectionReview(ok_to_keep=False), [detail], BODY, _index())
    out = reconcile_support(was_minor, verdict, Checked([unsupported], []), BODY, _index())
    assert [(i.severity, i.type) for i in out.new_issues] == [("major", "unsupported_citation")]
    assert out.to_review(was_minor, BODY).must_fix


def test_a_detail_without_a_reason_is_still_a_minor_card_and_a_single_stage_check_reads_it_as_partial() -> None:
    from test_citation_check import _finding

    plain = _finding(BODY, 0, K1)
    detail = type(plain)(plain.sentence, plain.keys, (), detail=True)
    issue = support_issue(detail, BODY, _index())
    assert issue.severity == "minor" and "one specific detail" in issue.description
    stage1 = _verdicts((1, "partial", "?"), (2, "supported", ""))
    check = _two_stage()
    _run(check, _fake(stage1, [_verdicts((1, "partial", "Not the year."))]))
    record = {"citations": citation_records(BODY, CONTEXT, _index(), None, check)}
    single = SupportCheck()
    single.remember(record, _index())
    fake = FakeLLM()
    [checked] = _run(single, fake)
    assert checked.findings == [] and fake.chat_calls("CitationSupport") == []  # partial again, no card, no request
