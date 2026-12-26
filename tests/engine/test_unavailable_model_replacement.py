"""A deployment's text model the endpoint does not offer (issue #433): the mini
model, a copy-editor, the proofread model. The main model - the run's, the
project's - answers in its place from then on, and the switch is said: an event
for a run, a warning on a proofread card, the models a polish report lists."""

from __future__ import annotations

from pathlib import Path

import openai
import pytest
from pydantic import BaseModel

from engine.config import LLMSettings
from engine.errors import ReviseModelUnavailable
from engine.events import MemorySink
from engine.llm.client import LLMClient
from engine.llm.usage import UsageLedger
from engine.polish.copyedit import copyedit
from engine.proofread import ProofreadRequest, proofread
from fake_llm import FakeLLM

GONE = "gateway/retired-mini"
MAIN = "fake-model"


class Answer(BaseModel):
    title: str


MESSAGES = [{"role": "user", "content": "Give an answer."}]


def _client(fake: FakeLLM, tmp_path: Path, **overrides) -> tuple[LLMClient, MemorySink]:
    params = {"base_url": "http://fake.local/v1", "api_key": "k", "model": MAIN, "mini_model": GONE, "max_retries": 3}
    params.update(overrides)
    sink = MemorySink()
    client = LLMClient(
        LLMSettings(**params), ledger=UsageLedger(tmp_path / "u.jsonl"), sink=sink, concurrency=4,
        transport=fake.transport(),
    )
    return client, sink


def _models(fake: FakeLLM) -> list[str]:
    return [call.model for call in fake.chat_calls()]


async def test_the_main_model_answers_for_a_mini_model_the_endpoint_does_not_offer(tmp_path: Path) -> None:
    fake = FakeLLM(served_models=(MAIN,))
    client, sink = _client(fake, tmp_path)
    assert (await client.structured(MESSAGES, Answer, label="a", role="mini")).title
    assert _models(fake) == [GONE, MAIN]
    # From then on the main model is asked straight away, by every fork.
    fork = client.fork(UsageLedger(None), MemorySink())
    await fork.structured(MESSAGES, Answer, label="b", role="mini")
    await client.complete_text(MESSAGES, label="c", model=GONE)
    assert _models(fake) == [GONE, MAIN, MAIN, MAIN]
    assert client.in_place_of(GONE) == MAIN and client.in_place_of(MAIN) == MAIN
    (warning,) = [e for e in sink.events if e["level"] == "warning"]
    assert GONE in warning["message"] and MAIN in warning["message"]
    assert warning["payload"] == {"model": GONE, "replacement": MAIN}
    await client.aclose()


async def test_a_fork_with_another_main_model_answers_with_its_own(tmp_path: Path) -> None:
    fake = FakeLLM(served_models=(MAIN, "other-main"))
    client, _sink = _client(fake, tmp_path)
    await client.structured(MESSAGES, Answer, label="a", role="mini")
    other = client.fork(UsageLedger(None), MemorySink(), LLMSettings(
        base_url="http://fake.local/v1", api_key="k", model="other-main", mini_model=GONE,
    ))
    await other.structured(MESSAGES, Answer, label="b", role="mini")
    assert _models(fake)[-1] == "other-main"
    await client.aclose()


async def test_the_main_model_and_a_vision_model_are_never_replaced(tmp_path: Path) -> None:
    fake = FakeLLM(served_models=("something-else",))
    client, _sink = _client(fake, tmp_path)
    with pytest.raises(openai.BadRequestError):
        await client.structured(MESSAGES, Answer, label="a")
    assert _models(fake) == [MAIN]
    fake = FakeLLM(served_models=(MAIN,))
    client, _sink = _client(fake, tmp_path, vision_model=GONE)
    with pytest.raises(openai.BadRequestError):
        await client.complete_text(MESSAGES, label="v", model=GONE)
    assert _models(fake) == [GONE]
    await client.aclose()


async def test_other_failures_are_not_answered_by_the_main_model(tmp_path: Path) -> None:
    from fake_llm import Fault

    fake = FakeLLM(faults=[Fault(status=400, times=None, message="Invalid request: messages too long")])
    client, _sink = _client(fake, tmp_path, mini_model="fake-mini")
    with pytest.raises(openai.BadRequestError):
        await client.complete_text(MESSAGES, label="a", role="mini")
    assert set(_models(fake)) == {"fake-mini"}
    await client.aclose()


async def test_a_polish_report_lists_the_model_that_edited(tmp_path: Path) -> None:
    fake = FakeLLM(served_models=(MAIN,))
    client, _sink = _client(fake, tmp_path)
    outcome = await copyedit("Ein Satz mit einem Fehler.\n", language="de", llm=client, models=(GONE,))
    assert not outcome.all_failed
    assert outcome.models == [MAIN] and outcome.replaced == {GONE: MAIN}
    await client.aclose()


def _proofread_request(*models: str, main: str = MAIN) -> ProofreadRequest:
    return ProofreadRequest(
        body_markdown="Some text with a eror.\n", models=models,
        llm=LLMSettings(base_url="http://fake.local/v1", api_key="k", model=main, mini_model=main, pricing_disabled=True),
    )


async def test_a_proofread_with_a_retired_deployment_model_is_done_by_the_projects_and_says_so() -> None:
    fake = FakeLLM(served_models=(MAIN,))
    result = await proofread(_proofread_request(GONE), MemorySink(), transport=fake.transport())
    assert result.model == MAIN
    assert any(GONE in w and MAIN in w for w in result.warnings)


async def test_a_proofread_whose_projects_model_is_retired_too_names_the_projects() -> None:
    fake = FakeLLM(served_models=("something-else",))
    with pytest.raises(ReviseModelUnavailable) as info:
        await proofread(_proofread_request(GONE), MemorySink(), transport=fake.transport())
    assert info.value.model == MAIN


async def test_concurrent_callers_of_a_retired_model_warn_once_and_all_get_answers(tmp_path: Path) -> None:
    import asyncio

    fake = FakeLLM(served_models=(MAIN,))
    client, sink = _client(fake, tmp_path)
    results = await asyncio.gather(*(client.structured(MESSAGES, Answer, label=f"c{i}", role="mini") for i in range(5)))
    assert all(r.title for r in results)
    assert len([e for e in sink.events if e["level"] == "warning" and GONE in e["message"]]) == 1
    await client.aclose()


async def test_a_retired_model_is_asked_again_after_a_while(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from engine.llm import client as client_module

    fake = FakeLLM(served_models=(MAIN,))
    client, _sink = _client(fake, tmp_path)
    await client.structured(MESSAGES, Answer, label="a", role="mini")
    assert client.in_place_of(GONE) == MAIN
    monkeypatch.setattr(client_module, "UNAVAILABLE_TTL_S", 0.0)
    assert client.in_place_of(GONE) == GONE
    await client.aclose()
