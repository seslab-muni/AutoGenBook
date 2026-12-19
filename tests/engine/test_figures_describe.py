"""Figure descriptions with the optional vision role (`engine.figures.describe`)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import figure_fixtures as fx
from engine.config import LLMSettings, llm_settings_from_env
from engine.errors import ConfigError
from engine.events import MemorySink
from engine.figures.describe import FigureDescriber
from engine.figures.mine import MANIFEST, SourceFigures, mine_source
from engine.llm.client import LLMClient
from engine.llm.usage import UsageLedger
from fake_llm import FakeLLM, Fault


def _llm(fake: FakeLLM, tmp_path: Path, **overrides: object) -> LLMClient:
    params: dict[str, object] = {"base_url": "http://fake.local/v1", "api_key": "k", "model": "m-main", "vision_model": "m-vision"}
    params.update(overrides)
    return LLMClient(
        LLMSettings(**params), ledger=UsageLedger(tmp_path / "usage.jsonl"), sink=MemorySink(), concurrency=2,  # type: ignore[arg-type]
        transport=fake.transport(),
    )


@pytest.fixture
def mined(tmp_path: Path) -> SourceFigures:
    kb = tmp_path / "kb"
    kb.mkdir()
    fx.make_pdf(kb / "report.pdf")
    return mine_source(kb / "report.pdf", kb, tmp_path / "figures")


def test_vision_role_settings() -> None:
    settings = llm_settings_from_env({"AUTOGENBOOK_VISION_MODEL": "qwen-vl", "AUTOGENBOOK_VISION_BASE_URL": "HTTPS://Vision.example/v1/"})
    assert settings.resolve("vision") == "qwen-vl"
    assert settings.vision_base_url == "https://vision.example/v1"
    with pytest.raises(ConfigError):
        llm_settings_from_env({}).resolve("vision")


async def test_without_a_vision_model_nothing_happens(mined: SourceFigures, tmp_path: Path) -> None:
    fake = FakeLLM()
    outcome = await FigureDescriber(_llm(fake, tmp_path, vision_model=None)).describe(mined)
    assert outcome.disabled and outcome.described == 0 and not fake.calls
    assert all(not f.description for f in mined.figures)


async def test_describes_kept_figures_with_the_image_attached(mined: SourceFigures, tmp_path: Path) -> None:
    fake = FakeLLM()
    outcome = await FigureDescriber(_llm(fake, tmp_path), cache_dir=tmp_path / "cache").describe(mined)
    assert outcome.described == len(mined.kept) == 2 and not outcome.disabled
    calls = fake.chat_calls("FigureDescription")
    assert {c.model for c in calls} == {"m-vision"}
    parts = next(m for m in calls[0].messages if m["role"] == "user")["content"]
    assert parts[0]["type"] == "text" and "Caption: Figure 1 Growth of service employment" in parts[0]["text"]
    assert parts[1]["image_url"]["url"].startswith("data:image/jpeg;base64,")
    chart = mined.kept[0]
    assert chart.kind == "diagram" and chart.description.startswith("A diagram showing Figure 1")
    saved = json.loads((mined.directory / MANIFEST).read_text(encoding="utf-8"))
    assert saved["figures"][0]["description"] == chart.description


async def test_cache_answers_the_second_time(mined: SourceFigures, tmp_path: Path) -> None:
    cache = tmp_path / "cache"
    await FigureDescriber(_llm(FakeLLM(), tmp_path), cache_dir=cache).describe(mined)
    fake = FakeLLM()
    outcome = await FigureDescriber(_llm(fake, tmp_path), cache_dir=cache).describe(mined, force=True)
    assert outcome.cached == 2 and outcome.described == 0 and not fake.chat_calls()


async def test_decorative_pictures_are_set_aside(mined: SourceFigures, tmp_path: Path) -> None:
    fake = FakeLLM(overrides={"FigureDescription": lambda call: {"kind": "decorative", "description": "A logo.", "useful": False}})
    outcome = await FigureDescriber(_llm(fake, tmp_path)).describe(mined)
    assert outcome.set_aside == 2
    assert all(f.excluded and f.exclude_reason == "decorative" for f in mined.figures if f.kind == "decorative")
    assert not mined.kept


async def test_a_model_without_image_input_turns_describing_off(mined: SourceFigures, tmp_path: Path) -> None:
    fault = Fault(400, times=None, message="This model does not support image_url content")
    fake = FakeLLM(faults=[fault])
    sink_warnings: list[str] = []
    describer = FigureDescriber(_llm(fake, tmp_path), concurrency=1, warn=sink_warnings.append)
    outcome = await describer.describe(mined)
    assert "does not accept images" in outcome.disabled and outcome.described == 0
    assert outcome.failed == 1  # the second figure was never sent (the first went down the format ladder)
    assert sink_warnings and "caption text" in sink_warnings[0]
    assert all(not f.description for f in mined.figures)


async def test_transient_failures_give_up_after_three(tmp_path: Path) -> None:
    kb = tmp_path / "kb"
    kb.mkdir()
    fx.make_long_pdf(kb / "long.pdf", 5)
    figures = mine_source(kb / "long.pdf", kb, tmp_path / "figures")
    fake = FakeLLM(faults=[Fault(500, times=None)])
    outcome = await FigureDescriber(_llm(fake, tmp_path, max_retries=0), concurrency=1).describe(figures)
    assert outcome.failed == 3 and "failed requests in a row" in outcome.disabled


def test_chat_key_never_goes_to_another_host(mined: SourceFigures, tmp_path: Path) -> None:
    fake = FakeLLM()
    describer = FigureDescriber(_llm(fake, tmp_path, vision_base_url="http://elsewhere.example/v1"))
    assert not describer.available and "AUTOGENBOOK_VISION_API_KEY" in describer._disabled  # noqa: SLF001
    same_host = FigureDescriber(_llm(fake, tmp_path, vision_base_url="http://fake.local/v2"))
    assert same_host.available


async def test_an_image_refused_after_others_were_accepted_is_one_failure(tmp_path: Path) -> None:
    kb = tmp_path / "kb"
    kb.mkdir()
    fx.make_long_pdf(kb / "long.pdf", 3)
    figures = mine_source(kb / "long.pdf", kb, tmp_path / "figures")
    calls = {"n": 0}

    def match(call: object) -> bool:
        calls["n"] += 1
        return calls["n"] == 2  # the second request is refused: "image too large"

    fake = FakeLLM(faults=[Fault(400, match=match, times=None, message="image too large")])
    outcome = await FigureDescriber(_llm(fake, tmp_path, max_retries=0), concurrency=1).describe(figures)
    assert not outcome.disabled and outcome.described == 2 and outcome.failed == 1


async def test_a_slow_endpoint_is_bounded_by_timeout_and_budget(tmp_path: Path) -> None:
    kb = tmp_path / "kb"
    kb.mkdir()
    fx.make_long_pdf(kb / "long.pdf", 4)
    figures = mine_source(kb / "long.pdf", kb, tmp_path / "figures")
    fake = FakeLLM(latency_s=2.0)
    describer = FigureDescriber(_llm(fake, tmp_path), concurrency=1, request_timeout_s=0.2, budget_s=0.5)
    outcome = await describer.describe(figures)
    assert outcome.described == 0 and outcome.disabled
    assert outcome.failed <= 3
