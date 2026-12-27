"""The structured-output guard (issue #475, `LLMSettings.guard`): a structured request sent with a
reasoning effort is streamed, stopped at a run of whitespace or capped, and asked once more at the
fallback effort - never sent to a JSON repair; a broken stream is asked again unstreamed; requests at
effort `none` (or without one) pass through unchanged."""

from __future__ import annotations

from pathlib import Path

import pytest

from fake_llm import ChatReply, Fault, FakeLLM
from helpers import api_argv, engine_env, make_work_dir, run_cli
import responders
from responders import node_key_of

# Production's settings: everything at `none`, the reviewer at `low`.
PROD = {"AUTOGENBOOK_LLM_REASONING_EFFORT": "none", "AUTOGENBOOK_REVIEWER_REASONING_EFFORT": "low"}


def _once_per_section(bad):  # noqa: ANN001, ANN202
    """A responder whose first reply per section is `bad(call)`, then the normal one."""
    seen: set[str] = set()

    def respond(call):  # noqa: ANN001, ANN202 - FakeCall
        key = node_key_of(call.prompt) or ""
        if key not in seen:
            seen.add(key)
            return bad(call)
        return responders.respond(call)

    respond.seen = seen  # type: ignore[attr-defined]
    return respond


def _run(tmp_path: Path, fake: FakeLLM, name: str, **extra: str):  # noqa: ANN202
    argv, env = api_argv(make_work_dir(tmp_path, name=name), outline="generate")
    return run_cli(argv[2:], fake=fake, env={**env, **engine_env(tmp_path), **PROD, **extra})


def test_a_review_that_turns_into_whitespace_is_stopped_and_asked_again_at_none(tmp_path: Path) -> None:
    # What the Czech bench book showed: a quotation closed with an unescaped ASCII quote ends the
    # JSON string, and the model emits whitespace until its limit.
    respond = _once_per_section(lambda call: '{"ok_to_keep": true, "issues": [{"description": "pojem „AI"' + "\t\n" * 300)
    fake = FakeLLM(overrides={"SectionReview": respond})
    run = _run(tmp_path, fake, "ws")
    assert run.exit_code == 0, run.text
    reviews = fake.chat_calls("SectionReview")
    seen = respond.seen
    assert seen and len(reviews) >= 2 * len(seen)
    first = [c for c in reviews if c.body.get("reasoning_effort") == "low"]
    assert all(c.stream and c.body.get("max_tokens") == 24000 for c in first)
    assert sum(c.body.get("reasoning_effort") == "none" for c in reviews) == len(seen)
    assert not any("cannot be used" in str(c.messages[-1].get("content")) for c in reviews), "never a JSON repair"
    # Requests at `none` pass through: not streamed, no cap.
    assert not any(c.stream or c.body.get("max_tokens") for c in fake.chat_calls("SectionDraft"))
    stats = run.run_meta()["stats"]["llm_guard"]
    assert stats["whitespace"] == stats["fell_back"] == len(seen) and stats["capped"] == stats["failed"] == 0
    assert stats["guarded"] >= len(reviews) - len(seen)
    assert "ran into a run of whitespace at reasoning effort low; asking once more at none" in run.text


def test_a_review_cut_off_at_the_cap_is_asked_again_not_repaired(tmp_path: Path) -> None:
    respond = _once_per_section(lambda call: ChatReply(content='{"ok_to_keep": true, "issues": [', finish_reason="length"))
    fake = FakeLLM(overrides={"SectionReview": respond})
    run = _run(tmp_path, fake, "cap")
    assert run.exit_code == 0, run.text
    stats = run.run_meta()["stats"]["llm_guard"]
    assert stats["capped"] == stats["fell_back"] == len(respond.seen) and stats["failed"] == 0
    assert not any("cannot be used" in str(c.messages[-1].get("content")) for c in fake.chat_calls("SectionReview"))


def test_a_broken_stream_is_asked_again_unstreamed(tmp_path: Path) -> None:
    fault = Fault(status=0, timeout=True, times=None, match=lambda c: c.stream and c.schema_name == "SectionReview")
    fake = FakeLLM(faults=[fault])
    run = _run(tmp_path, fake, "broken", OPENROUTER_MAX_RETRIES="0", AUTOGENBOOK_LLM_RETRY_BUDGET_S="0")
    assert run.exit_code == 0, run.text
    answered = [c for c in fake.chat_calls("SectionReview") if not c.stream]
    assert answered and all(c.body.get("max_tokens") == 24000 for c in answered)
    stats = run.run_meta()["stats"]["llm_guard"]
    assert stats["stream_errors"] == len(answered) and stats["failed"] == 0


def test_the_guard_can_be_switched_off(tmp_path: Path) -> None:
    fake = FakeLLM()
    run = _run(tmp_path, fake, "off", AUTOGENBOOK_LLM_GUARD="0")
    assert run.exit_code == 0, run.text
    assert not any(c.stream or c.body.get("max_tokens") for c in fake.chat_calls("SectionReview"))
    assert run.run_meta()["stats"]["llm_guard"]["guarded"] == 0


def test_the_whitespace_watch_counts_only_whitespace_outside_strings() -> None:
    from engine.errors import WhitespaceRunError
    from engine.llm.client import _whitespace_watch

    watch = _whitespace_watch("x", 64)["on_delta"]
    watch('{"cell": "a' + " " * 100 + 'b \\" still in the string ' + " " * 90 + '", "n": 1')  # padded text: no abort
    watch = _whitespace_watch("x", 64)["on_delta"]
    watch('{"body": "pojem „AI"')  # the string closed by an unescaped quote
    for _ in range(9):
        watch("\t" * 7)  # 63 characters, split across deltas
    with pytest.raises(WhitespaceRunError):
        watch("\n")
    assert _whitespace_watch("x", 0) == {}
    # A retried stream starts from the top: a break inside a string does not flip the next reply's strings.
    watch = _whitespace_watch("x", 64)["on_delta"]
    watch('{"title": "half a str')
    watch.reset()
    watch('{"cell": "a' + " " * 70 + 'b"}')


def test_a_fallback_cut_off_again_fails_the_request(tmp_path: Path) -> None:
    fake = FakeLLM(overrides={"SectionReview": lambda call: '{"ok_to_keep": true, "issues": [{"description": "„AI"' + "\t" * 200})
    run = _run(tmp_path, fake, "fails-again", AUTOGENBOOK_LLM_GUARD_FALLBACK_EFFORT="minimal")
    stats = run.run_meta()["stats"]["llm_guard"]
    assert stats["failed"] >= 1 and stats["fell_back"] == 0
    assert {c.body.get("reasoning_effort") for c in fake.chat_calls("SectionReview")} == {"low", "minimal"}


def test_a_fallback_effort_the_endpoint_refuses_counts_as_a_failure(tmp_path: Path) -> None:
    respond = _once_per_section(lambda call: '{"ok_to_keep": true, "issues": [{"description": "„AI"' + "\t" * 200)
    refuse = Fault(status=400, times=None, message="Reasoning is mandatory for this endpoint and cannot be disabled.",
                   match=lambda c: c.schema_name == "SectionReview" and c.body.get("reasoning_effort") == "none")
    fake = FakeLLM(overrides={"SectionReview": respond}, faults=[refuse])
    run = _run(tmp_path, fake, "refused")
    stats = run.run_meta()["stats"]["llm_guard"]
    assert stats["whitespace"] >= 1 and stats["failed"] == stats["whitespace"] and stats["fell_back"] == 0


def test_requests_without_an_effort_or_at_default_pass_through(tmp_path: Path) -> None:
    fake = FakeLLM()
    run = _run(tmp_path, fake, "unset", AUTOGENBOOK_LLM_REASONING_EFFORT="", AUTOGENBOOK_REVIEWER_REASONING_EFFORT="")
    assert run.exit_code == 0, run.text
    assert not any(c.stream for c in fake.chat_calls())
    assert not any(c.body.get("max_tokens") for c in fake.chat_calls("SectionReview") + fake.chat_calls("SectionDraft"))
    assert run.run_meta()["stats"]["llm_guard"]["guarded"] == 0


def test_a_streamed_answer_filed_under_reasoning_content_is_taken(tmp_path: Path) -> None:
    """vLLM without think tags files a finished answer under reasoning_content; streamed, it must be
    taken as the unstreamed path takes it - not sent to a JSON repair."""
    import json as _json

    def respond(call):  # noqa: ANN001, ANN202 - FakeCall
        return ChatReply(content="", reasoning=_json.dumps(responders.respond(call)))

    fake = FakeLLM(overrides={"SectionReview": respond})
    run = _run(tmp_path, fake, "reasoning")
    assert run.exit_code == 0, run.text
    assert not any("cannot be used" in str(c.messages[-1].get("content")) for c in fake.chat_calls("SectionReview"))
