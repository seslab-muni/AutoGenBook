"""The output-language guard (issue #223): detection, the agent-level retry /
fallback / failure ladder, and what a wrong-language pass does to a run."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

import pytest

from engine.agents.base import Agent
from engine.agents.models import SectionDraft
from engine.config import LLMSettings, llm_settings_from_env
from engine.errors import LanguageMismatch
from engine.llm.client import LANGUAGE_STATS
from engine.pipeline.book import REVIEWER
from engine.revision import SECTION_REVISER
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


def test_tables_quotes_lists_and_indented_code_in_a_source_language_do_not_count() -> None:
    table = CS + "\n\n| Model | Training data | Use in the classroom |\n|---|---|---|\n| GPT | web text and books from the internet | writing and feedback for the students |"
    refs = CS + "\n\nDoporučená literatura:\n\n1. The Evolution of the Service-Dominant Logic and Its Impact on the Theory of Marketing [kb_a]\n2. A Survey of the Use of Large Language Models in the Education of the Future [kb_b]"
    quote = "Autor to shrnuje takto:\n\n> The model is only as good as the data it was trained on, and the way it is used in the classroom is what matters in the end.\n\n" + CS
    code = CS + "\n\n    for item in the_list_of_items:\n        print(the item and the value of it for the user)"
    assert [language_mismatch(t, "cs") for t in (table, refs, quote, code)] == [None] * 4


@pytest.mark.parametrize("text", [
    "Tabulka shrnuje rozdíly.\n\n| Model | Training data | Use in the classroom |\n|---|---|---|\n| GPT | web text and books from the internet | writing and feedback |\n\nRozdíly jsou zásadní.",
    "Premisa zní:\n\n> The model is only as good as the data it was trained on, and the way it is used in the classroom is what matters.",
    "Hlavní zdroje:\n\n1. The Evolution of the Service-Dominant Logic and Its Impact on the Theory of Marketing [@vargo2008]\n"
    "2. A Survey of the Use of Large Language Models in the Education of the Future [kb_b]",
])
def test_a_short_czech_lead_in_to_english_source_material_is_not_flagged(text: str) -> None:
    assert language_mismatch(text, "cs") is None


def test_an_all_bullet_english_section_is_still_caught() -> None:
    bullets = "- The model predicts the next token in the sequence\n- It is trained on a large amount of text from the web\n- It can sound convincing even when it is wrong"
    assert language_mismatch(bullets, "cs") == "en"


def test_a_language_without_a_profile_is_only_told_from_english() -> None:
    slovenian = "Veliki jezikovni modeli so nevronske mreže, ki so naučene na ogromnih zbirkah besedil, zato lahko zvenijo prepričljivo in so za učitelje zelo uporabni pri pripravi gradiv za pouk."
    assert language_mismatch(slovenian, "sl") is None  # reads as Czech, which says nothing for Slovenian
    assert language_mismatch(EN, "sl") == "en"


def test_the_fallback_model_comes_from_the_environment() -> None:
    assert llm_settings_from_env({"AUTOGENBOOK_LLM_FALLBACK_MODEL": " gpt-oss-120b "}).fallback_model == "gpt-oss-120b"
    assert llm_settings_from_env({}).fallback_model is None


def test_rendered_language_names_map_back_to_codes() -> None:
    assert [normalize_language(n) for n in ("Czech", "British English", "American English", "German")] == ["cs", "en", "en", "de"]


def test_only_agents_that_write_document_text_close_with_the_output_language() -> None:
    assert WRITER.messages(_VALUES)[-1]["content"].rstrip().splitlines()[-1].startswith("Output language: Czech.")
    review = REVIEWER.messages({"language_name": "Czech", "book_title": "", "target_readers": "", "glossary": "", "neighbours": "",
                                "node_key": "1", "section_title": "", "section_summary": "", "target_words": 300,
                                "retrieved_context": "", "citation_check": "", "figures": "(none)", "section_body": ""})
    assert "Output language:" not in review[-1]["content"]  # its findings are English by design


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
    language_stats: dict[str, int] = field(default_factory=lambda: dict(LANGUAGE_STATS))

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
    *_brief, wrong, retry = llm.calls[1]["messages"]
    assert wrong["role"] == "assistant" and EN in wrong["content"]  # the model sees what it wrote
    assert retry["role"] == "user" and "written in British English, but this document is in Czech" in retry["content"]
    assert llm.calls[1]["model"] is None  # the same model first
    assert llm.language_stats == {**LANGUAGE_STATS, "checked": 1, "mismatches": 1, "fixed_by_retry": 1}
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


async def test_force_mini_skips_the_fallback_model() -> None:
    llm = _LLM([EN, EN], settings=LLMSettings(model="m", mini_model="m", fallback_model="fallback-model", force_mini=True))
    with pytest.raises(LanguageMismatch):
        await WRITER.run(llm, _VALUES)  # type: ignore[arg-type]
    assert len(llm.calls) == 2


async def test_the_copilot_only_warns_a_user_may_ask_for_a_translation() -> None:
    llm = _LLM([EN])
    values = {"language_name": "Czech", **{k: "x" for k in ("boundary", "document_kind", "book_title", "target_readers", "glossary",
              "neighbours", "outline", "section_title", "section_summary", "writing_settings", "instruction", "requirements",
              "retrieved_context", "section_body")}}

    class _Revision(_LLM):
        async def structured(self, messages, output, **kwargs):  # noqa: ANN001, ANN201
            self.calls.append({"messages": messages, **kwargs})
            return output(body_markdown=self.bodies[len(self.calls) - 1], summary="", changes_made=[])

    llm = _Revision([EN])
    out = await SECTION_REVISER.run(llm, values)  # type: ignore[arg-type]
    assert out.body_markdown == EN and len(llm.calls) == 1
    assert "Output language:" not in llm.calls[0]["messages"][-1]["content"]
    assert llm.language_stats["kept"] == 1 and any(level == "warning" for _s, level, _m in llm.sink.events)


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

    def english_operations(call: Any) -> dict:
        return {"operations": [{"op": "insert_after", "p": 0, "text": english_revision(call)["body_markdown"]}],
                "summary": "", "changes_made": []}

    work, _fake, run = _czech_run(tmp_path, {"SectionRevision": english_revision, "TargetedRevision": english_operations})
    assert run.exit_code == 0, run.text
    meta = json.loads((work / "out" / "run_meta.json").read_text(encoding="utf-8"))
    sections = sorted((work / "out" / "sections").glob("*.md"))
    assert sections and all(prose_language(p.read_text(encoding="utf-8")) == "cs" for p in sections)
    language = meta["stats"]["language"]
    # Every revise (and consistency patch) came back English twice and was dropped as a failed pass.
    assert language["mismatches"] == language["failed"] > 0 and language["fixed_by_retry"] == 0
    assert any("revise" in passes for passes in meta["stats"]["passes_skipped"].values())


def test_english_figure_captions_in_a_czech_section_are_a_mismatch() -> None:
    """Issue #187: captions are the model's prose too; the image syntax hides them from the prose."""
    from engine.spec.language import language_mismatch

    body = (
        "Rámec pracovního systému popisuje, jak lidé a stroje vykonávají práci a jak se jednotlivé prvky "
        "vzájemně ovlivňují v rámci organizace, a proto je užitečný pro analýzu.\n\n"
        "![The framework shows how the participants, the information and the technologies of a system work together](fig:fig_a_page_2_1)"
    )
    assert language_mismatch(body, "cs") == "en"
    czech = body.replace(
        "The framework shows how the participants, the information and the technologies of a system work together",
        "Rámec ukazuje, jak spolu pracují účastníci, informace a technologie systému",
    )
    assert language_mismatch(czech, "cs") is None
