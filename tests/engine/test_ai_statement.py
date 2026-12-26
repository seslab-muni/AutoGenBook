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
    sections=12, drafted=10, revised=7, edited=6, by_people=2, unknown=0, suggestions=1,
    models=["qwen3.8-flash-next"], editors=["Kateřina Novotná", "Jiří Dvořák"], commenters=["Žofie Řeháková"],
)


def test_czech() -> None:
    assert statement_markdown(FULL, language="cs") == [
        "## Jak text vznikl {.unnumbered}",
        "Text vznikl s pomocí systému AutoGenBook, který s využitím generativní umělé inteligence "
        "(jazykový model: qwen3.8-flash-next) navrhuje text ze zdrojů, jež vybrali a nahráli autoři.",
        "Systém navrhl 10 z 12 oddílů a jeho automatická kontrola z nich následně upravila 7. "
        "Lidé napsali 2 oddíly bez návrhu systému. Lidé upravili 6 oddílů po návrhu systému. "
        "V 1 oddílu lidé přijali formulace navržené asistentem AI.",
        "Text upravovali: Kateřina Novotná a Jiří Dvořák. Text komentovali: Žofie Řeháková.",
        "Citace systém automaticky zkontroloval proti citovaným pasážím zdrojů. "
        "Taková kontrola může chyby přehlédnout a nenahrazuje čtení člověkem.",
    ]


def test_english() -> None:
    parts = statement_markdown(FULL, language="en")
    assert parts[0] == "## How this text was prepared {.unnumbered}"
    assert parts[2] == (
        "The system drafted 10 of the 12 sections; its automated review then revised 7 of them. "
        "People wrote 2 sections without a system draft. People changed 6 sections after the system's draft. "
        "In 1 section, people accepted wording suggested by the AI assistant."
    )
    assert parts[3] == "Edited by Kateřina Novotná and Jiří Dvořák. Commented on by Žofie Řeháková."


def test_only_what_the_facts_support() -> None:
    # Nothing drafted, nothing suggested: no claim of AI use and no citation-check sentence.
    human = statement_markdown(AiUse(sections=3, by_people=3), language="cs")
    assert human[1] == "Žádnou část textu nenavrhl systém umělé inteligence."
    assert not any("Citace" in part for part in human)
    # Zero counts leave their sentence out; a record that began late says so.
    late = statement_markdown(AiUse(sections=5, drafted=2, unknown=3), language="cs")
    assert late[2] == (
        "Systém navrhl 2 z 5 oddílů. "
        "U 3 oddílů záznam neuvádí, jak text vznikl (vznikl dříve, než se záznam začal vést)."
    )
    assert statement_markdown(AiUse(sections=1, edited=1, drafted=1, unknown=1), language="cs")[2].endswith(
        "Lidé upravili 1 oddíl po návrhu systému. U 1 oddílu záznam neuvádí, jak text vznikl "
        "(vznikl dříve, než se záznam začal vést)."
    )
    # No percentages, ever.
    assert not any("%" in part for part in statement_markdown(FULL, language="en") + statement_markdown(FULL, language="cs"))
    # A Slovak or German book gets the English statement.
    assert statement_markdown(FULL, language="de")[0].startswith("## How this text")


def test_facts_from_json_are_bounded() -> None:
    use = AiUse.from_json({"sections": "12", "drafted": -3, "editors": ["A", " ", 5] + ["x"] * 100, "models": "nope"})
    assert (use.sections, use.drafted, use.models) == (12, 0, [])
    assert use.editors[:2] == ["A", "5"] and len(use.editors) == 50


@requires_pandoc
def test_the_statement_reaches_word_and_latex(tmp_path: Path) -> None:
    body = "## Úvod\n\nText.\n\n" + "\n\n".join(statement_markdown(FULL, language="cs")) + "\n"
    docx = markdown_to_docx(body, tmp_path / "book.docx", title="Kniha", author="A", language="cs", resource_dir=tmp_path)
    with zipfile.ZipFile(docx) as archive:
        text = re.sub(r"<[^>]+>", " ", archive.read("word/document.xml").decode("utf-8"))
    assert "Jak text vznikl" in text and not re.search(r"\d\s+Jak text vznikl", text)  # a heading, unnumbered
    assert "Text upravovali: Kateřina Novotná a Jiří Dvořák." in re.sub(r"\s+", " ", text)
    tex = tmp_path / "book.tex"
    markdown_to_latex(body, tex, title="Kniha", author="A", language="cs")
    source = tex.read_text(encoding="utf-8")
    assert re.search(r"\\(chapter|section)\*\{Jak text vznikl\}", source)
    assert "Žofie Řeháková" in source


def test_an_export_closes_with_the_statement(tmp_path: Path) -> None:
    """`--ai-use` on an export (no LLM calls): the Markdown ends with the statement after the
    references; an unreadable facts file leaves it out with a warning."""
    import json

    from fake_llm import FakeLLM
    from helpers import copy_legacy_work_dir, run_cli

    work = copy_legacy_work_dir(tmp_path)
    facts = tmp_path / "ai_use.json"
    facts.write_text(json.dumps({"sections": 3, "drafted": 3, "models": ["m"], "editors": ["Alice"]}), encoding="utf-8")
    argv = ["--mode", "book", "-i", str(work / "book_input.txt"), "-o", str(work / "out"), "--use-txt", "--resume",
            "--export-tex", "--no-pdf", "--no-tex"]
    run = run_cli(argv + ["--ai-use", str(facts)], fake=FakeLLM(), tmp_path=tmp_path)
    assert run.exit_code == 0, run.text
    markdown = next(p for p in (work / "out").glob("*.md") if p.name != "README.md").read_text(encoding="utf-8")
    # The sample book is Czech: so is its statement.
    assert markdown.rstrip().endswith("Taková kontrola může chyby přehlédnout a nenahrazuje čtení člověkem.")
    assert "## Jak text vznikl" in markdown and "Text upravovali: Alice." in markdown
    assert "{.unnumbered}" not in markdown
    facts.write_text("{not json", encoding="utf-8")
    broken = run_cli(argv + ["--ai-use", str(facts)], fake=FakeLLM(), tmp_path=tmp_path)
    assert broken.exit_code == 0 and "no statement added" in broken.text
