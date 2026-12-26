"""The statement of AI use closing an exported book (issue #384): only what the facts support,
in Czech for a Czech book, and the same in Markdown, LaTeX and Word."""

from __future__ import annotations

import re
import zipfile
from pathlib import Path

from helpers import requires_pandoc

from engine.assemble.ai_statement import AiUse, statement_markdown
from engine.assemble.docx import markdown_to_docx
from engine.assemble.latex import markdown_to_latex

FULL = AiUse(
    sections=12, drafted=10, revised=7, edited=6, by_people=2, unknown=0, suggestions=1, runs=3,
    models=["qwen3.8-flash-next"], editors=2, commenters=1,
)


def test_czech() -> None:
    assert statement_markdown(FULL, language="cs") == [
        "## Jak text vznikl {.unnumbered}",
        "Text vznikl s pomocí systému AutoGenBook, který s využitím generativní umělé inteligence "
        "(hlavní jazykový model: qwen3.8-flash-next) navrhuje text ze zdrojů, jež vybrali a nahráli autoři.",
        "Systém navrhl 10 z 12 oddílů a jeho automatická kontrola z nich následně upravila 7. "
        "Lidé napsali 2 oddíly bez návrhu systému. Lidé upravili 6 oddílů po návrhu systému. "
        "V 1 oddílu lidé přijali formulace navržené asistentem AI.",
        "Text upravovali 2 lidé. Text komentoval 1 člověk.",
        "Za obsah textu odpovídají jeho autoři.",
    ]


def test_english() -> None:
    parts = statement_markdown(FULL, language="en")
    assert parts[0] == "## How this text was prepared {.unnumbered}"
    assert parts[2] == (
        "The system drafted 10 of the 12 sections; its automated review then revised 7 of them. "
        "People wrote 2 sections without a system draft. People changed 6 sections after the system's draft. "
        "In 1 section, people accepted wording suggested by the AI assistant."
    )
    assert parts[3] == "2 people edited the text. 1 person commented on it."
    assert parts[4:] == ["The authors are responsible for the content of this text."]


def test_only_what_the_facts_support() -> None:
    # Nothing drafted, suggested or generated: no claim of AI use.
    human = statement_markdown(AiUse(sections=3, by_people=3, editors=1), language="cs")
    assert human[1] == "Žádnou část textu nenavrhl systém umělé inteligence."
    # A book from before the record: never a denial; the system's use is said, the sections are unknown.
    old = statement_markdown(AiUse(sections=12, unknown=12, runs=2, models=["m"]), language="cs")
    assert old[1].startswith("V tomto projektu byl použit systém AutoGenBook")
    assert old[2] == "U 12 oddílů záznam neuvádí, jak text vznikl (vznikl dříve, než se záznam začal vést)."
    assert not any("Žádnou" in part for part in old)
    unrun = statement_markdown(AiUse(sections=2, unknown=2), language="en")
    assert not any("No part" in part for part in unrun)
    # A run long ago, but people rewrote every printed section: no claim that AI made this text.
    rewritten = statement_markdown(AiUse(sections=1, by_people=1, runs=1), language="cs")
    assert rewritten[1] == "Žádnou část textu nenavrhl systém umělé inteligence."
    # One section, several models, web searches, the assistant's own sections.
    one = statement_markdown(AiUse(sections=1, drafted=1, runs=1, models=["a", "b"], web=True), language="cs")
    assert "(hlavní jazykové modely: a a b)" in one[1] and "a z výsledků vyhledávání na webu" in one[1]
    assert one[2] == "Systém navrhl 1 z 1 oddílu."
    assert statement_markdown(AiUse(sections=1, drafted=1, runs=1), language="en")[2] == "The system drafted 1 of the 1 section."
    assert statement_markdown(AiUse(sections=3, by_assistant=3), language="cs")[2] == "Asistent AI na žádost lidí navrhl 3 oddíly."
    assert statement_markdown(AiUse(sections=5, edited=5, drafted=5, editors=7), language="cs")[3] == "Text upravovalo 7 lidí."
    # No percentages, no names, ever; a model name is literal text.
    assert not any("%" in part for part in statement_markdown(FULL, language="en") + statement_markdown(FULL, language="cs"))
    assert "\\[x\\]" in statement_markdown(AiUse(drafted=1, sections=1, models=["[x](y)"]), language="en")[1]
    # A Slovak or German book gets the English statement.
    assert statement_markdown(FULL, language="de")[0].startswith("## How this text")


def test_every_variant_closes_with_the_authors_responsibility() -> None:
    """The authors' declaration is not a fact from the record: switching the statement on makes it,
    so it closes the statement whatever the record says - no AI at all, a book from before the
    record, nothing known - and names no one."""
    variants = {
        "ai": FULL,
        "no AI": AiUse(sections=3, by_people=3),
        "before the record, AI used then": AiUse(sections=12, unknown=12, runs=2, models=["m"]),
        "before the record, nothing known": AiUse(sections=2, unknown=2),
        "empty": AiUse(),
    }
    for name, use in variants.items():
        cs, en = statement_markdown(use, language="cs"), statement_markdown(use, language="en")
        assert cs[-1] == "Za obsah textu odpovídají jeho autoři." and cs.count(cs[-1]) == 1, name
        assert en[-1] == "The authors are responsible for the content of this text." and en.count(en[-1]) == 1, name
        assert len(cs) >= 2 and cs[-2].endswith(".") and en[-2].endswith("."), name  # follows a whole sentence (or the heading)


def test_facts_from_json_are_bounded() -> None:
    use = AiUse.from_json({"sections": "12", "drafted": -3, "editors": ["A", " ", 5], "models": "nope", "web": 1})
    assert (use.sections, use.drafted, use.models, use.editors, use.web) == (12, 0, [], 2, True)


@requires_pandoc
def test_the_statement_reaches_word_and_latex(tmp_path: Path) -> None:
    body = "## Úvod\n\nText.\n\n" + "\n\n".join(statement_markdown(FULL, language="cs")) + "\n"
    docx = markdown_to_docx(body, tmp_path / "book.docx", title="Kniha", author="A", language="cs", resource_dir=tmp_path)
    with zipfile.ZipFile(docx) as archive:
        text = re.sub(r"<[^>]+>", " ", archive.read("word/document.xml").decode("utf-8"))
    assert "Jak text vznikl" in text and not re.search(r"\d\s+Jak text vznikl", text)  # a heading, unnumbered
    assert "Text upravovali 2 lidé." in re.sub(r"\s+", " ", text)
    assert "Za obsah textu odpovídají jeho autoři." in re.sub(r"\s+", " ", text)
    tex = tmp_path / "book.tex"
    markdown_to_latex(body, tex, title="Kniha", author="A", language="cs")
    source = tex.read_text(encoding="utf-8")
    assert re.search(r"\\(chapter|section)\*\{Jak text vznikl\}", source)
    assert "upravovali 2 lidé" in source
    assert "Za obsah textu odpovídají jeho autoři." in re.sub(r"\s+", " ", source)


def test_an_export_closes_with_the_statement(tmp_path: Path) -> None:
    """`--ai-use` on an export (no LLM calls): the Markdown ends with the statement after the
    references; an unreadable facts file leaves it out with a warning."""
    import json

    from fake_llm import FakeLLM
    from helpers import copy_legacy_work_dir, run_cli

    work = copy_legacy_work_dir(tmp_path)
    facts = tmp_path / "ai_use.json"
    facts.write_text(json.dumps({"sections": 3, "drafted": 3, "models": ["m"], "editors": 1}), encoding="utf-8")
    argv = ["--mode", "book", "-i", str(work / "book_input.txt"), "-o", str(work / "out"), "--use-txt", "--resume",
            "--export-tex", "--no-pdf", "--no-tex"]
    run = run_cli(argv + ["--ai-use", str(facts)], fake=FakeLLM(), tmp_path=tmp_path)
    assert run.exit_code == 0, run.text
    markdown = next(p for p in (work / "out").glob("*.md") if p.name != "README.md").read_text(encoding="utf-8")
    # The sample book is Czech: so is its statement.
    assert markdown.rstrip().endswith("Text upravoval 1 člověk.\n\nZa obsah textu odpovídají jeho autoři.")
    assert "## Jak text vznikl" in markdown
    assert "{.unnumbered}" not in markdown
    facts.write_text("{not json", encoding="utf-8")
    broken = run_cli(argv + ["--ai-use", str(facts)], fake=FakeLLM(), tmp_path=tmp_path)
    assert broken.exit_code == 0 and "no statement added" in broken.text
