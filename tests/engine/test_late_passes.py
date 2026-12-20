"""A failed late pass (review, revise, length, consistency patch) never costs a
section its text (#181): the section keeps the last good version, the run
records a warning and still succeeds. Only a failed draft leaves a section
without text, and the run then says which section and why."""

from __future__ import annotations

import asyncio
import random
import re
from pathlib import Path

import pytest

from engine.assemble.markdown import read_section
from engine.pipeline.passes import LeafText, run_pass
from fake_llm import Fault, FakeLLM
from helpers import engine_env, make_work_dir
from responders import node_key_of


def _leaves(graph: dict) -> list[str]:
    parents = {p for p, _c in graph["edges"]}
    return [k for k in graph["nodes"] if k != "book" and k not in parents]


def _key(call) -> str | None:  # noqa: ANN001 - FakeCall
    """The section a request is about (the length prompt names it as `Section <key>:`)."""
    match = re.search(r"(?m)^Section ([0-9-]+):", call.prompt)
    return node_key_of(call.prompt) or (match.group(1) if match else None)


def _is_patch(call) -> bool:  # noqa: ANN001 - FakeCall
    return "do not add new ones" in call.prompt


PASSES = {
    "review": lambda c: c.schema_name == "SectionReview",
    "revise": lambda c: c.schema_name == "SectionRevision" and not _is_patch(c),
    "length": lambda c: c.schema_name == "LengthAdjustment",
    "consistency": lambda c: c.schema_name == "SectionRevision" and _is_patch(c),
}
FAULTS = {
    "429": lambda match: Fault(status=429, match=match, times=None, message="Limit type: max_parallel_requests. Current limit: 4"),
    "502": lambda match: Fault(status=502, match=match, times=None, message="Bad Gateway"),
    "timeout": lambda match: Fault(status=0, match=match, times=None, timeout=True),
}
def _short_draft(call) -> dict:  # noqa: ANN001 - FakeCall
    """A draft far below its length target, so the length pass runs."""
    import responders

    draft = responders.respond(call)
    draft["body_markdown"] = draft["body_markdown"].split("\n\n")[0]
    return draft


# No retry budget and no retries: the pass fails on its first error.
STRICT = {"AUTOGENBOOK_LLM_RETRY_BUDGET_S": "0", "OPENROUTER_MAX_RETRIES": "0"}


def _run(tmp_path: Path, fake: FakeLLM, retries: dict[str, str] = STRICT):  # noqa: ANN202
    from helpers import api_argv, run_cli

    work = make_work_dir(tmp_path)
    argv, env = api_argv(work, outline="generate")
    return run_cli(argv[2:], fake=fake, env={**env, **engine_env(work.parent, **retries)})


@pytest.mark.parametrize("fault", sorted(FAULTS))
@pytest.mark.parametrize("stage", sorted(PASSES))
def test_a_failed_late_pass_keeps_the_previous_text(tmp_path: Path, stage: str, fault: str) -> None:
    fake = FakeLLM(faults=[FAULTS[fault](PASSES[stage])], overrides={"SectionDraft": _short_draft} if stage == "length" else {})
    run = _run(tmp_path, fake)
    assert run.exit_code == 0, run.text
    hit = {_key(c) for c in fake.calls if c.schema_name and PASSES[stage](c)}
    assert hit, f"the fake never reached the {stage} pass"
    leaves = _leaves(run.graph())
    sections = {key: read_section(run.out_dir / "sections" / f"{key}.md") for key in leaves}
    assert all(text.strip() for text in sections.values())
    stats = run.run_meta()["stats"]
    assert stats["failed_tasks"] == [] and stats["skipped_tasks"] == []
    assert set(stats["passes_skipped"]) == hit and all(stage in p for p in stats["passes_skipped"].values())
    assert any(f"{stage} failed for section" in line and "keeping the previous text" in line for line in run.lines)
    if stage == "revise":
        assert not any("(revised)" in sections[key] for key in hit)  # the unrevised draft, not an empty section


def test_a_failed_draft_fails_the_run_naming_the_section_and_the_reason(tmp_path: Path) -> None:
    fake = FakeLLM(faults=[Fault(status=502, match=lambda c: c.schema_name == "SectionDraft" and node_key_of(c.prompt) == "1-1-1",
                                 times=None, message="Bad Gateway")])
    run = _run(tmp_path, fake)
    assert run.exit_code == 1
    error = run.run_meta()["error"]
    assert error.startswith("1 section(s) have no text (1-1-1: ") and "502" in error


def test_a_throttled_revise_within_the_budget_still_revises(tmp_path: Path) -> None:
    """With no retries left (OPENROUTER_MAX_RETRIES=0) a 429 is retried for the time budget."""
    fake = FakeLLM(faults=[Fault(status=429, match=PASSES["revise"], times=2, retry_after=0)])
    run = _run(tmp_path, fake, {"OPENROUTER_MAX_RETRIES": "0", "AUTOGENBOOK_LLM_RETRY_BUDGET_S": "60"})
    assert run.exit_code == 0, run.text
    assert run.run_meta()["stats"]["passes_skipped"] == {}
    revised = {node_key_of(c.prompt) for c in fake.chat_calls("SectionRevision") if c.status == 200 and not _is_patch(c)}
    assert revised and all("(revised)" in read_section(run.out_dir / "sections" / f"{k}.md") for k in revised)


@pytest.mark.parametrize("seed", range(4))
def test_random_late_pass_failures_never_empty_a_section(tmp_path: Path, seed: int) -> None:
    """Property: whatever subset of late-pass requests fails, every section
    that had a draft ends with text, and the run succeeds."""
    rng = random.Random(seed)
    late = ("SectionReview", "SectionVerification", "SectionRevision", "LengthAdjustment", "ConsistencyReport")
    flaky = Fault(status=rng.choice([429, 502, 503]), times=None,
                  match=lambda c: c.schema_name in late and rng.random() < 0.5)
    run = _run(tmp_path, FakeLLM(faults=[flaky]))
    assert run.exit_code == 0, run.text
    for key in _leaves(run.graph()):
        assert read_section(run.out_dir / "sections" / f"{key}.md").strip()


# ------------------------------------------------------------ unit level
def test_work_files_of_the_previous_engine_version_still_load() -> None:
    """Resume after an upgrade: stage files without `skipped` (and a draft without `rounds`/`review`)."""
    old_draft = {"body": "b", "summary": "s", "key_terms": ["t"], "context": "c"}
    old_review = {**old_draft, "review": {"ok_to_keep": True, "issues": []}}
    old_revise = {**old_review, "rounds": 2}
    assert LeafText.from_work(old_draft) == LeafText("b", "s", ["t"], "c")
    assert LeafText.from_work(old_review).review == {"ok_to_keep": True, "issues": []}
    text = LeafText.from_work(old_revise)
    assert (text.rounds, text.skipped) == (2, [])
    assert LeafText.from_work(text.to_work()) == text


def test_offer_refuses_an_empty_replacement() -> None:
    text = LeafText("draft", summary="s")
    assert not text.offer("  \n", "new summary")
    assert (text.body, text.summary) == ("draft", "s")
    assert text.offer("better", "")
    assert (text.body, text.summary) == ("better", "s")


@pytest.mark.parametrize("seed", range(50))
def test_run_pass_keeps_the_last_accepted_text(seed: int) -> None:
    """Property: a pass that offers random candidates (some empty) and may
    fail at any point leaves the last non-empty candidate, or the start."""
    rng = random.Random(seed)
    candidates = [rng.choice(["", " ", f"v{i}", f"version {i}\n\nmore"]) for i in range(rng.randint(0, 6))]
    fail_at = rng.randint(0, len(candidates))

    async def apply(text: LeafText) -> None:
        for i, candidate in enumerate(candidates):
            if i == fail_at:
                raise RuntimeError("Error code: 429")
            text.offer(candidate)

    text = LeafText("the draft")
    error = asyncio.run(run_pass("revise", text, apply))
    accepted = [c for c in candidates[:fail_at] if c.strip()]
    assert text.body == (accepted[-1] if accepted else "the draft")
    assert (error is not None) == (fail_at < len(candidates))
    assert text.skipped == (["revise"] if error else [])


def test_run_pass_propagates_cancellation_and_fail_fast() -> None:
    async def cancelled(_t: LeafText) -> None:
        raise asyncio.CancelledError

    async def schema(_t: LeafText) -> None:
        raise ValueError("schema")

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(run_pass("review", LeafText("x"), cancelled))
    with pytest.raises(ValueError):
        asyncio.run(run_pass("review", LeafText("x"), schema, reraise=lambda exc: isinstance(exc, ValueError)))
