"""Targeted revision (issue #249): paragraph operations validated and applied
by the engine; protected spans survive, a refused operation never loses text."""

from __future__ import annotations

from engine.agents.models import ParagraphOp
from engine.pipeline.targeted import mask_section, numbered, plan_operations

BODY = (
    "Babbage designed the Difference Engine in 1822 [kb_a_1_chunk_1].\n\n"
    "Its method of finite differences replaces multiplication by addition: $\\Delta f(x) = f(x+1) - f(x)$.\n\n"
    "The engine was never finished in his lifetime.\n\n"
    "Babbage designed the Difference Engine to tabulate polynomials."
)


def op(kind: str, p: int, **kw) -> ParagraphOp:
    return ParagraphOp(op=kind, p=p, **kw)


def paragraphs(text: str) -> list[str]:
    return text.split("\n\n")


def test_the_reviser_sees_numbered_masked_paragraphs() -> None:
    shown = numbered(mask_section(BODY))
    assert shown.startswith("[1] Babbage designed the Difference Engine in 1822 ⟦0⟧.")
    assert "[2] Its method of finite differences replaces multiplication by addition: ⟦1⟧." in shown
    assert "kb_a_1_chunk_1" not in shown and "\\Delta" not in shown


def test_each_operation_kind() -> None:
    plan = plan_operations(BODY, [
        op("replace", 3, find="never finished", text="not completed"),
        op("delete", 4),
        op("insert_after", 1, text="It was funded by the British government."),
        op("rewrite", 1, text="In 1822 Babbage proposed the Difference Engine ⟦0⟧."),
    ])
    assert plan.rejected == []
    assert paragraphs(plan.text) == [
        "In 1822 Babbage proposed the Difference Engine [kb_a_1_chunk_1].",
        "It was funded by the British government.",
        paragraphs(BODY)[1],
        "The engine was not completed in his lifetime.",
    ]
    assert plan.changed_share == 0.75  # rewrite 1, delete 4, one insert over 4 paragraphs


def test_moves_are_relative_to_the_numbering_shown() -> None:
    plan = plan_operations(BODY, [op("move_after", 3, to=0), op("insert_after", 0, text="Opening.")])
    assert plan.rejected == []
    original = paragraphs(BODY)
    assert paragraphs(plan.text) == ["Opening.", original[2], original[0], original[1], original[3]]
    assert paragraphs(plan_operations(BODY, [op("move_after", 1, to=4)]).text) == [*original[1:], original[0]]


def test_protected_spans_cannot_be_changed_lost_or_invented() -> None:
    cases = {
        "foreign_token": [op("rewrite", 3, text="It was never finished ⟦1⟧.")],  # borrows the formula of paragraph 2
        "broken_token": [op("insert_after", 4, text="See ⟦9.")],
        "duplicate_token": [op("rewrite", 2, text="Differences ⟦1⟧ and again ⟦1⟧.")],
    }
    for reason, ops in cases.items():
        plan = plan_operations(BODY, ops)
        assert [r.reason for r in plan.rejected] == [reason], reason
        assert plan.text == BODY, reason
    # The formula paragraph keeps its formula through a rewrite; a citation may go with its claim.
    plan = plan_operations(BODY, [op("rewrite", 2, text="Finite differences turn multiplication into addition: ⟦1⟧."),
                                  op("rewrite", 1, text="Babbage designed the Difference Engine.")])
    assert plan.rejected == [] and "$\\Delta f(x) = f(x+1) - f(x)$" in plan.text and "kb_a_1_chunk_1" not in plan.text
    # A formula may go with the claim it states (e.g. one the review found invented).
    assert plan_operations(BODY, [op("rewrite", 2, text="No formula any more.")]).rejected == []
    assert plan_operations(BODY, [op("replace", 2, find="addition: ⟦1⟧", text="addition")]).rejected == []
    # Code, figures, links and headings stay.
    figured = BODY + "\n\n![A difference table](fig:fig_a_1) and the text after it."
    assert [r.reason for r in plan_operations(figured, [op("rewrite", 5, text="Only text now.")]).rejected] == ["protected"]
    assert [r.reason for r in plan_operations(figured, [op("replace", 5, find="⟦2⟧ and", text="And")]).rejected] == ["protected"]
    # A new paragraph may cite a source again (a citation token reused); a raw new marker is plain text here.
    plan = plan_operations(BODY, [op("insert_after", 3, text="The design survives ⟦0⟧.")])
    assert plan.rejected == [] and plan.text.count("[kb_a_1_chunk_1]") == 2
    # A replacement may drop the citation of a claim it removes, or cite a source the section already cites.
    plan = plan_operations(BODY, [op("replace", 1, find="in 1822 ⟦0⟧", text="in the 1820s"),
                                  op("replace", 3, find="lifetime", text="lifetime ⟦0⟧")])
    assert plan.rejected == [] and plan.text.count("[kb_a_1_chunk_1]") == 1 and "lifetime [kb_a_1_chunk_1]" in plan.text


def test_refused_operations_leave_their_paragraph_and_the_rest_applies() -> None:
    plan = plan_operations(BODY, [
        op("replace", 3, find="not in the text", text="x"),
        op("replace", 1, find="Babbage", text="Charles Babbage"),
        op("delete", 1),  # conflicts with the replace before it
        op("rewrite", 9, text="No such paragraph."),
        op("frobnicate", 2),
        op("move_after", 2, to=1),  # next to itself: a no-op
        op("replace", 4, find="Babbage designed", text="Babbage designed"),
    ])
    assert [r.reason for r in plan.rejected] == ["not_found", "conflict", "paragraph", "unknown_op", "move", "noop"]
    assert paragraphs(plan.text)[0].startswith("Charles Babbage designed") and paragraphs(plan.text)[1:] == paragraphs(BODY)[1:]
    assert plan.report()["applied"] == [{"op": "replace", "p": 1, "find": "Babbage", "text": "Charles Babbage"}]


def test_ambiguous_and_overlapping_replacements_are_refused() -> None:
    body = "The engine and the engine.\n\nSecond paragraph about the analytical engine."
    plan = plan_operations(body, [op("replace", 1, find="engine", text="machine")])
    assert [r.reason for r in plan.rejected] == ["ambiguous"]
    plan = plan_operations(body, [op("replace", 2, find="about the analytical", text="on the"),
                                  op("replace", 2, find="analytical engine", text="Engine")])
    assert [r.reason for r in plan.rejected] == ["overlap"] and plan.text.endswith("Second paragraph on the engine.")


def test_no_operations_keep_the_text_byte_for_byte() -> None:
    plan = plan_operations(BODY + "\n", [])
    assert plan.text == BODY + "\n" and plan.changed_share == 0.0


def test_a_protected_span_written_out_counts_as_its_token() -> None:
    """Models often copy a formula or a citation verbatim instead of its token."""
    plan = plan_operations(BODY, [
        op("rewrite", 2, text="Finite differences turn multiplication into addition: $\\Delta f(x) = f(x+1) - f(x)$."),
        op("replace", 1, find="1822 [kb_a_1_chunk_1]", text="1822 [kb_a_1_chunk_1], as his notes show"),
    ])
    assert plan.rejected == []
    assert "addition: $\\Delta f(x) = f(x+1) - f(x)$." in plan.text and "[kb_a_1_chunk_1], as his notes show" in plan.text
