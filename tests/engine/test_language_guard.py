"""The output-language guard (issue #223): detection, the agent-level retry /
fallback / failure ladder, and what a wrong-language pass does to a run."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

import pytest

from engine.agents.base import Agent
from engine.agents.models import SectionDraft
from engine.config import LLMSettings
from engine.errors import LanguageMismatch
from engine.prompts import render
from engine.spec.language import language_mismatch, normalize_language, prose_language
from fake_llm import FakeLLM
from helpers import api_run, make_work_dir
from responders import filler_paragraphs, section_draft

CS = "Velké jazykové modely jsou neuronové sítě trénované na obrovských sbírkách textu, a proto mohou znít přesvědčivě [kb_a_chunk_1]."
EN = "Large language models are neural networks trained on huge collections of text, and that is why they can sound convincing [kb_a]."
SK = "Veľké jazykové modely sú neurónové siete trénované na obrovských zbierkach textu, a preto môžu znieť presvedčivo, ako aj ďalšie."
DE = "Große Sprachmodelle sind neuronale Netze, die auf riesigen Textsammlungen trainiert werden, und das ist der Grund, warum sie überzeugend klingen."


@pytest.mark.parametrize(("text", "expected"), [(CS, "cs"), (EN, "en"), (SK, "sk"), (DE, "de")])
def test_prose_language(text: str, expected: str) -> None:
    assert prose_language(text) == expected


def test_prose_language_is_none_when_it_cannot_tell() -> None:
    assert prose_language("Citace AI") is None  # a title alone is too short
    assert prose_language("y x " * 500) is None  # one repeated stopword is no evidence
    assert prose_language("$E = mc^2$ `print(x)` https://example.org/a [kb_x]") is None


def test_non_prose_spans_do_not_count() -> None:
    # An English quotation, code and citations inside Czech prose leave it Czech.
    text = CS + ' Autoři to shrnují větou "the model is only as good as the data it was trained on and the way it is used". `for x in range(10): print(x)`'
    assert language_mismatch(text, "cs") is None
    assert language_mismatch(EN, "cs") == "en"


def test_czech_and_slovak_need_letters_to_differ() -> None:
    assert language_mismatch(SK, "cs") == "sk"  # ľ, ô, ä and no ě/ř/ů
    assert language_mismatch(CS, "sk") == "cs"
    neutral = "Model je nástroj a jeho výstup je potrebné overiť, ako aj zdroje a dáta pre výučbu na škole v tejto časti."
    assert language_mismatch(neutral, "cs") is None or language_mismatch(neutral, "cs") == "sk"


def test_rendered_language_names_map_back_to_codes() -> None:
    assert [normalize_language(n) for n in ("Czech", "British English", "American English", "German")] == ["cs", "en", "en", "de"]


def test_writer_prompt_restates_the_output_language_last() -> None:
    values = {name: "x" for name in ("book_title", "book_summary", "target_readers", "additional_requirements", "glossary",
                                       "outline", "neighbours", "node_key", "section_title", "section_summary", "target_words",
                                       "heading_rule", "equation_guidance", "retrieved_context", "figures", "figure_limit")}
    messages = render("book/writer", {**values, "language_name": "Czech"})
    assert messages[-1]["content"].rstrip().splitlines()[-1].startswith("Output language: Czech.")


# --------------------------------------------------------------- agent ladder
class _Sink:
    def __init__(self) -> None:
        self.events: list[tuple[str, str, str]] = []

    def emit(self, stage: str, message: str, *, level: str = "info", node_key: str | None = None, payload: Any = None) -> None:
        self.events.append((stage, level, message))


@dataclass
class _LLM:
    """`LLMClient` stand-in: hands out `bodies` one per call and records the calls."""

    bodies: list[str]
    settings: LLMSettings = field(default_factory=lambda: LLMSettings(model="main-model", mini_model="main-model"))
    sink: _Sink = field(default_factory=_Sink)
    calls: list[dict[str, Any]] = field(default_factory=list)
    language_stats: dict[str, int] = field(
        default_factory=lambda: {"checked": 0, "mismatches": 0, "fixed_by_retry": 0, "fixed_by_fallback": 0, "failed": 0}
    )

    async def structured(self, messages: list[dict[str, str]], output: type, **kwargs: Any) -> Any:
        self.calls.append({"messages": messages, **kwargs})
        return output(body_markdown=self.bodies[len(self.calls) - 1], summary="", key_terms=[], citations_used=[], figures_used=[])


WRITER = Agent("book/writer", SectionDraft, "book.writer", text_fields=("body_markdown",))
_VALUES = {
    "language_name": "Czech", "book_title": "Kniha", "book_summary": "Shrnutí", "target_readers": "studenti",
    "additional_requirements": "(none)", "glossary": "(none)", "outline": "- Oddíl", "neighbours": "(none)", "node_key": "1",
    "section_title": "Oddíl", "section_summary": "Shrnutí oddílu", "target_words": 300, "heading_rule": "", "equation_guidance": "",
    "retrieved_context": "(none)", "figures": "(none)", "figure_limit": 0,
}


async def test_a_reply_in_the_right_language_is_taken_as_is() -> None:
    llm = _LLM([CS])
    out = await WRITER.run(llm, _VALUES)  # type: ignore[arg-type]
    assert out.body_markdown == CS and len(llm.calls) == 1
    assert llm.language_stats["checked"] == 1 and llm.language_stats["mismatches"] == 0


async def test_a_wrong_language_reply_is_asked_again_with_the_mismatch_named() -> None:
    llm = _LLM([EN, CS])
    out = await WRITER.run(llm, _VALUES)  # type: ignore[arg-type]
    assert out.body_markdown == CS
    retry = llm.calls[1]["messages"][-1]["content"]
    assert "written in British English, but this document is in Czech" in retry
    assert llm.calls[1]["model"] is None  # the same model first
    assert llm.language_stats == {"checked": 1, "mismatches": 1, "fixed_by_retry": 1, "fixed_by_fallback": 0, "failed": 0}
    assert any(level == "warning" and "instead of Czech" in msg for _s, level, msg in llm.sink.events)


async def test_the_fallback_model_writes_when_the_retry_is_still_wrong() -> None:
    llm = _LLM([EN, EN, CS], settings=LLMSettings(model="main-model", mini_model="main-model", fallback_model="fallback-model"))
    out = await WRITER.run(llm, _VALUES)  # type: ignore[arg-type]
    assert out.body_markdown == CS and llm.calls[2]["model"] == "fallback-model"
    assert llm.language_stats["fixed_by_fallback"] == 1
    assert any("fallback model fallback-model" in msg for _s, _l, msg in llm.sink.events)


async def test_still_wrong_raises_language_mismatch() -> None:
    llm = _LLM([EN, EN, EN], settings=LLMSettings(model="main-model", mini_model="main-model", fallback_model="fallback-model"))
    with pytest.raises(LanguageMismatch, match="main-model and the fallback model fallback-model kept answering in British English instead of Czech"):
        await WRITER.run(llm, _VALUES)  # type: ignore[arg-type]
    assert llm.language_stats["failed"] == 1 and len(llm.calls) == 3


async def test_no_fallback_when_it_is_the_model_that_failed() -> None:
    llm = _LLM([EN, EN], settings=LLMSettings(model="main-model", mini_model="main-model", fallback_model="main-model"))
    with pytest.raises(LanguageMismatch):
        await WRITER.run(llm, _VALUES)  # type: ignore[arg-type]
    assert len(llm.calls) == 2


async def test_agents_without_text_fields_are_not_checked() -> None:
    llm = _LLM([EN])
    await Agent("book/writer", SectionDraft, "book.writer").run(llm, _VALUES)  # type: ignore[arg-type]
    assert llm.language_stats["checked"] == 0


# ------------------------------------------------------------- through a run
def _czech_run(tmp_path, overrides: dict[str, Any]):
    work = make_work_dir(tmp_path, bench="cs_book")
    fake = FakeLLM(overrides=overrides)
    return work, fake, api_run(work, fake)


def _english_draft(call: Any) -> dict:
    draft = section_draft(call)
    draft["body_markdown"] = filler_paragraphs("an English section", 300, cite=[], seed="en", language="en")
    return draft


def test_a_draft_in_the_wrong_language_fails_its_section(tmp_path) -> None:
    work, fake, run = _czech_run(tmp_path, {"SectionDraft": _english_draft})
    assert run.exit_code != 0
    assert "instead of Czech" in run.text
    meta = json.loads((work / "out" / "run_meta.json").read_text(encoding="utf-8"))
    assert meta["stats"]["language"]["failed"] >= 1
    # Each failing draft was asked once more before it failed.
    assert len(fake.chat_calls("SectionDraft")) == 2 * meta["stats"]["language"]["failed"]


def test_a_late_pass_in_the_wrong_language_keeps_the_czech_text(tmp_path) -> None:
    def english_revision(call: Any) -> dict:
        return {"body_markdown": filler_paragraphs("an English revision", 300, cite=[], seed="rev", language="en"),
                "summary": "", "changes_made": []}

    work, _fake, run = _czech_run(tmp_path, {"SectionRevision": english_revision})
    assert run.exit_code == 0, run.text
    meta = json.loads((work / "out" / "run_meta.json").read_text(encoding="utf-8"))
    sections = sorted((work / "out" / "sections").glob("*.md"))
    assert sections and all(prose_language(p.read_text(encoding="utf-8")) == "cs" for p in sections)
    language = meta["stats"]["language"]
    # Every revise (and consistency patch) came back English twice and was dropped as a failed pass.
    assert language["mismatches"] == language["failed"] > 0 and language["fixed_by_retry"] == 0
    assert any("revise" in passes for passes in meta["stats"]["passes_skipped"].values())
