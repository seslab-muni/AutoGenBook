"""The LLM copy-edit pass: edit validation (`engine.polish.edits`) and the
driver (`engine.polish.copyedit`) against the fake LLM."""

from __future__ import annotations

import pytest

from engine.agents.models import CopyEdit
from engine.config import LLMSettings
from engine.events import MemorySink
from engine.llm.client import LLMClient
from engine.llm.usage import UsageLedger
from engine.polish.copyedit import chunks, copyedit
from engine.polish.edits import apply_plan, plan_edits
from engine.polish.protect import TokenStyle, mask
from fake_llm import FakeLLM

CS = (
    "Většina úloh strojového učení lze formulovat jako minimalizace $f(x)$ [kb_ml_ab12cd34_page_80_1].\n\n"
    "Příliš malá rychlost vede k velmi pomalému konvergenci a výpočet není nikdy levný.\n\n"
    "**Mini-batch.** Odhad je založen na 32 příkladech a dvou průchodech, což zrychluje výpočet."
)


def _plan(edits: list[CopyEdit], text: str = CS):
    return plan_edits(text, mask(text, style=TokenStyle.BRACKET), edits)


def _edit(p: int, find: str, replace: str, kind: str = "grammar") -> CopyEdit:
    return CopyEdit(p=p, find=find, replace=replace, type=kind)


def test_accepted_edits_become_hunks_over_the_original() -> None:
    plan = _plan([_edit(1, "Většina úloh", "Většinu úloh"), _edit(2, "pomalému konvergenci", "pomalé konvergenci")])
    assert plan.rejected == []
    out = apply_plan(CS, plan)
    assert out.startswith("Většinu úloh strojového") and "k velmi pomalé konvergenci" in out
    assert all(CS[e.hunk.start : e.hunk.end] == e.hunk.removed for e in plan.accepted)


def test_an_edit_around_a_token_maps_back_to_the_span() -> None:
    masked = mask(CS, style=TokenStyle.BRACKET)
    plan = plan_edits(CS, masked, [_edit(1, f"minimalizace {masked.token(0)}", f"minimalizaci {masked.token(0)}")])
    assert apply_plan(CS, plan) == CS.replace("jako minimalizace $f(x)$", "jako minimalizaci $f(x)$")


@pytest.mark.parametrize(
    ("edit", "reason"),
    [
        (_edit(9, "x", "y"), "paragraph"),
        (_edit(1, "Většina", "Většina"), "noop"),
        (_edit(1, "neexistuje", "x"), "not_found"),
        (_edit(3, "a", "i"), "ambiguous"),
        (_edit(1, "jako minimalizace ⟦0⟧", "jako minimalizace"), "protected"),
        (_edit(3, "**Mini-batch.**", "Mini-batch."), "markup"),
        (_edit(3, "na 32 příkladech", "na 64 příkladech"), "number"),
        (_edit(3, "a dvou průchodech", "a tří průchodech"), "number"),
        (_edit(2, "výpočet není nikdy levný", "výpočet je nikdy levný"), "negation"),
        (_edit(2, "rychlost vede k velmi", "rychlost nevede k velmi"), "negation"),
        (_edit(2, "Příliš malá rychlost vede k velmi pomalému konvergenci", "Úplně jiná věta, která tu stojí místo původní věty"), "drift"),
    ],
)
def test_rejections(edit: CopyEdit, reason: str) -> None:
    plan = _plan([edit])
    assert plan.accepted == [] and [r.reason for r in plan.rejected] == [reason]


@pytest.mark.parametrize(
    ("find", "replace", "reason"),
    [
        ("tak je", "tak isn't", "negation"),
        ("tak je", "tak is’nt", "negation"),
        ("jsou rychlé", "nejsou rychlé", "negation"),
        ("Vždy platí", "Nikdy platí", "negation"),
        ("is likely here", "is unlikely here", "negation"),
        ("hodnota -5 tu", "hodnota 5 tu", "number"),
        ("asi 1,000 kusů", "asi 1.000 kusů", "number"),
        ("trvá 10 ms", "trvá 10 s", "number"),
        ("text \\*hvězdy\\*", "text *hvězdy*", "markup"),
        ("text ~~škrt~~", "text škrt", "markup"),
        ("Viz ⟦", "Podívejte se na ⟦", "protected"),
    ],
)
def test_guards_against_meaning_and_markup_changes(find: str, replace: str, reason: str) -> None:
    text = f"{find.replace('⟦', '$x$')} a dál."
    masked = mask(text, style=TokenStyle.BRACKET)
    paragraph = masked.text
    plan = plan_edits(text, masked, [_edit(1, find if find in paragraph else paragraph[: len(find)], replace)])
    assert plan.accepted == [] and [r.reason for r in plan.rejected] == [reason]


@pytest.mark.parametrize(
    ("find", "replace"),
    [("I dont know", "I don't know"), ("we cant go", "we can’t go"), ("V roce 2020 se", "V roce 2020, se"), ("trvá 10ms", "trvá 10 ms")],
)
def test_spelling_and_punctuation_fixes_around_guards_pass(find: str, replace: str) -> None:
    text = f"{find} a dál."
    plan = plan_edits(text, mask(text, style=TokenStyle.BRACKET), [_edit(1, find, replace)])
    assert plan.rejected == [] and len(plan.accepted) == 1


def test_a_list_marker_is_markup() -> None:
    text = "Úvod.\n- první položka\n- druhá"
    plan = plan_edits(text, mask(text, style=TokenStyle.BRACKET), [_edit(1, "\n- první", "\nprvní")])
    assert [r.reason for r in plan.rejected] == ["markup"]


def test_overlap_and_duplicates() -> None:
    a = _edit(2, "pomalému konvergenci", "pomalé konvergenci")
    plan = _plan([a, a, _edit(2, "velmi pomalému", "hodně pomalému")])
    assert len(plan.accepted) == 1 and [r.reason for r in plan.rejected] == ["overlap"]


def test_too_many_changes_reject_the_whole_section() -> None:
    small = [_edit(1, "Většina úloh", "Většinu úloh"), _edit(2, "pomalému konvergenci", "pomalé konvergenci")]
    assert len(_plan(small).accepted) == 2  # a short section may always change a little
    text = "\n\n".join(f"Věta číslo {i} je krátká a obsahuje chybné slovo{i}." for i in range(40))
    edits = [_edit(i + 1, f"chybné slovo{i}", f"opravené dlouhé slovní spojení{i}") for i in range(40)]
    plan = _plan(edits, text)
    assert plan.accepted == [] and {r.reason for r in plan.rejected} == {"section_share"}


def test_chunks_group_whole_paragraphs() -> None:
    paragraphs = ["a " * 200, "b " * 100, "c " * 10, "d " * 500]
    assert chunks(paragraphs, 350) == [(0, 3), (3, 4)]


def _client(fake: FakeLLM) -> LLMClient:
    settings = LLMSettings(base_url="http://fake.local/v1", api_key="k", model="main", mini_model="mini")
    return LLMClient(settings, ledger=UsageLedger(None), sink=MemorySink(), concurrency=2, transport=fake.transport())


TYPO = "Text o teh kořenech [kb_ml_ab12cd34_page_80_1] a dál, protože to tak je.\n\nDruhý odstavec bez chyby, který je dost dlouhý."


async def test_copyedit_applies_validated_edits_and_reports() -> None:
    fake = FakeLLM()
    out = await copyedit(TYPO, language="cs", llm=_client(fake), models=())
    assert out.text == TYPO.replace("teh", "the")
    assert out.models == ["mini"] and out.failed_chunks == []
    report = out.report()
    assert report["applied"][0]["kind"] == "spelling" and report["rejected"] == []
    calls = [c for c in fake.calls if c.schema_name == "CopyEdits"]
    assert len(calls) == 1 and "⟦0⟧" in calls[0].user and "[kb_ml" not in calls[0].user


async def test_union_of_models_and_failed_chunks() -> None:
    def per_model(call):  # noqa: ANN001
        if call.model == "broken":
            return {"edits": "not a list"}
        if call.model == "second":
            return {"edits": [{"p": 2, "find": "bez chyby", "replace": "zcela bez chyby", "type": "wording"}]}
        return {"edits": [{"p": 1, "find": "o teh kořenech", "replace": "o the kořenech", "type": "spelling"}]}

    out = await copyedit(TYPO, language="cs", llm=_client(FakeLLM(overrides={"CopyEdits": per_model})), models=("first", "second", "broken"))
    assert "o the kořenech" in out.text and "zcela bez chyby" in out.text
    assert [f["model"] for f in out.failed_chunks] == ["broken"]


async def test_edits_outside_the_chunk_are_rejected() -> None:
    def respond(call):  # noqa: ANN001
        return {"edits": [{"p": 2, "find": "bez chyby", "replace": "zcela bez chyby", "type": "wording"}]}

    text = "První odstavec je tady. " * 30 + "\n\nDruhý odstavec bez chyby, který je dost dlouhý a pokračuje dál."
    out = await copyedit(text, language="cs", llm=_client(FakeLLM(overrides={"CopyEdits": respond})), models=("m",), chunk_words=10)
    # One paragraph per chunk: the chunk of paragraph 1 may not edit paragraph 2.
    assert [r.reason for r in out.plan.rejected] == ["paragraph"] and len(out.plan.accepted) == 1


async def test_english_prompt_names_the_variant() -> None:
    fake = FakeLLM()
    await copyedit("A colour test.", language="en", llm=_client(fake), models=("m",), variant="US")
    system = next(c for c in fake.calls if c.schema_name == "CopyEdits").system
    assert "American English" in system and "American (`-ize`" in system


# ------------------------------------------------------------- proofread
from engine.errors import AnchorOrphaned, ReviseError  # noqa: E402
from engine.proofread import ProofreadRequest, proofread  # noqa: E402
from engine.util.anchors import make_anchor  # noqa: E402
from engine.util.textdiff import apply_hunks  # noqa: E402

SETTINGS = LLMSettings(base_url="http://fake.local/v1", api_key="k", model="main", mini_model="mini")
BODY = 'Jde k kořenům a "citace" o teh kořenech [kb_ml_ab12cd34_page_80_1] a dál.\n\nDruhý odstavec bez chyby, krátký.'


async def test_proofread_returns_typography_and_copyedit_hunks() -> None:
    fake = FakeLLM()
    result = await proofread(ProofreadRequest(body_markdown=BODY, language="cs", llm=SETTINGS), MemorySink(), transport=fake.transport())
    assert apply_hunks(BODY, result.hunks) == result.replacement_markdown
    assert "ke kořenům" in result.replacement_markdown and "„citace“" in result.replacement_markdown
    assert "o the kořenech" in result.replacement_markdown
    kinds = {h["removed"]: h["kind"] for h in result.to_dict()["hunks"]}
    assert "spelling" in kinds.values() and "typography" in kinds.values()
    assert {c.model for c in fake.calls if c.schema_name == "CopyEdits"} == {"main"}


async def test_proofread_range_changes_only_the_range() -> None:
    start = BODY.index("Druhý")
    anchor = make_anchor(BODY, start, len(BODY))
    result = await proofread(
        ProofreadRequest(body_markdown=BODY, scope="range", anchor=anchor, language="cs", llm=SETTINGS),
        MemorySink(), transport=FakeLLM().transport(),
    )
    assert all(h.start >= start for h in result.hunks) and result.replacement_markdown[:start] == BODY[:start]


async def test_proofread_range_that_cuts_a_formula_keeps_it() -> None:
    body = "Platí $x+1 = y$ a teh dál, krátce."
    start = body.index("1 = y")
    anchor = make_anchor(body, start, len(body))
    fake = FakeLLM(overrides={"CopyEdits": lambda call: {"edits": [
        {"p": 1, "find": "a teh dál", "replace": "a the dál", "type": "spelling"},
    ]}})
    result = await proofread(
        ProofreadRequest(body_markdown=body, scope="range", anchor=anchor, language="cs", llm=SETTINGS),
        MemorySink(), transport=fake.transport(),
    )
    assert "$x+1 = y$" in result.replacement_markdown and "a the dál" in result.replacement_markdown
    assert "x+1" not in next(c for c in fake.calls if c.schema_name == "CopyEdits").user  # masked whole


async def test_proofread_keeps_the_texts_own_english_variant() -> None:
    fake = FakeLLM()
    us = "We optimize the color of the organization and analyze it.\n\nA second paragraph."
    await proofread(ProofreadRequest(body_markdown=us, language="en", llm=SETTINGS), MemorySink(), transport=fake.transport())
    assert "American English" in next(c for c in fake.calls if c.schema_name == "CopyEdits").system


async def test_proofread_errors() -> None:
    with pytest.raises(AnchorOrphaned):
        await proofread(
            ProofreadRequest(body_markdown=BODY, scope="range", anchor={"quote": "nowhere to be found"}, llm=SETTINGS),
            MemorySink(), transport=FakeLLM().transport(),
        )
    broken = FakeLLM(overrides={"CopyEdits": lambda call: {"edits": "not a list"}})
    with pytest.raises(ReviseError):
        await proofread(ProofreadRequest(body_markdown=BODY, language="cs", llm=SETTINGS), MemorySink(), transport=broken.transport())
