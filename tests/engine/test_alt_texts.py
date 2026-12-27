"""Text alternatives of the figures a book prints (C2): drafted by the vision model from the picture,
the caption the book prints and the paragraph that refers to it; printed in every export."""

from __future__ import annotations

import json
import re
import zipfile
from pathlib import Path

import pytest

import figure_fixtures as fx
from engine.assemble.ai_statement import AiUse, statement_markdown
from engine.assemble.figures import captioned_warning
from engine.figures.alt import clean_alt, load_alts
from engine.figures.markers import placed_ids
from engine.graph.keys import section_number, sort_keys
from fake_llm import FakeLLM
from helpers import api_argv, engine_env, make_work_dir, requires_pandoc, run_cli


def _run(work: Path, fake: FakeLLM, *extra: str, vision: bool = True, **options):
    argv, env = api_argv(work, **options)
    env = {**env, **engine_env(work.parent)}
    if vision:
        env["AUTOGENBOOK_VISION_MODEL"] = "fake-vision"
    return run_cli(argv[2:] + list(extra), fake=fake, env=env)


@pytest.fixture
def book_with_figures(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    fx.every_figure_fits(monkeypatch)
    work = make_work_dir(tmp_path, with_kb=False)
    (work / "kb" / "src1").mkdir(parents=True)
    fx.make_pdf(work / "kb" / "src1" / "report.pdf")
    fx.make_image(work / "kb" / "src1" / "service-blueprint.png")
    run = _run(work, FakeLLM(), outline="generate", output_format="markdown", vision=False)
    assert run.exit_code == 0, run.text
    return work, run


def test_clean_alt() -> None:
    assert clean_alt('"Image of a bar chart: sales rise."') == "A bar chart: sales rise."
    assert clean_alt("Obrázek zobrazuje mapu.") == "Obrázek zobrazuje mapu."  # "Mapu" would dangle
    assert len(clean_alt("word " * 200)) <= 401


def test_alt_texts_are_drafted_from_the_picture_caption_and_paragraph(book_with_figures) -> None:
    work, run = book_with_figures
    placed = [f for p in (run.out_dir / "sections").glob("*.md") for f in placed_ids(p.read_text(encoding="utf-8"))]
    assert placed
    fake = FakeLLM()
    drafted = _run(work, fake, "--draft-alt-texts", outline="generate", resume=True)
    assert drafted.exit_code == 0, drafted.text
    alts = load_alts(run.out_dir)
    assert set(alts) == set(placed)
    for entry in alts.values():
        assert entry["alt"].startswith("Three boxes joined by arrows") and entry["state"] == "drafted"
    calls = fake.chat_calls("AltText")
    assert len(calls) == len(placed) and not fake.chat_calls("SectionDraft")
    assert all("Paragraph of the book that refers to it" in c.user and "(none)" not in c.user.split("refers to it:")[1][:10] for c in calls)
    assert drafted.run_meta()["run_kind"] == "alt_text"
    assert drafted.run_meta()["usage"]["by_label"]["figures.alt"]["requests"] == len(placed)


def test_without_a_vision_model_the_draft_fails_and_one_figure_can_be_asked(book_with_figures) -> None:
    work, run = book_with_figures
    off = _run(work, FakeLLM(), "--draft-alt-texts", outline="generate", resume=True, vision=False)
    assert off.exit_code != 0 and "text alternatives cannot be drafted" in off.text
    placed = sorted({f for p in (run.out_dir / "sections").glob("*.md") for f in placed_ids(p.read_text(encoding="utf-8"))})
    one = _run(work, FakeLLM(), "--draft-alt-texts", "--figure-keys", placed[0], outline="generate", resume=True)
    assert one.exit_code == 0, one.text
    assert list(load_alts(run.out_dir)) == [placed[0]]


@requires_pandoc
def test_every_export_carries_the_alt_text_and_the_statement_counts_it(book_with_figures) -> None:
    work, run = book_with_figures
    placed = sorted({f for p in (run.out_dir / "sections").glob("*.md") for f in placed_ids(p.read_text(encoding="utf-8"))})
    alts = {placed[0]: {"alt": 'Sales rise from 2 to 9 "units".', "state": "confirmed", "drafted": True, "source": "authors"}}
    if len(placed) > 1:
        alts[placed[1]] = {"alt": "A person wrote this one.", "state": "confirmed", "drafted": False, "source": "authors"}
    (run.out_dir / "figure_alts.json").write_text(json.dumps({"figures": alts}), encoding="utf-8")
    facts = work / "ai_use.json"
    facts.write_text(json.dumps({"sections": 3, "drafted": 3}), encoding="utf-8")
    export = _run(work, FakeLLM(), "--export-docx", "--ai-use", str(facts), outline="generate", resume=True, output_format="latex")
    assert export.exit_code == 0, export.text
    md = next(p for p in run.out_dir.glob("*.md") if p.name != "README.md").read_text(encoding="utf-8")
    assert '![Sales rise from 2 to 9 "units".](figures/' in md
    tex = next(run.out_dir.glob("*.tex")).read_text(encoding="utf-8")
    assert "alt={Sales rise from 2 to 9" in tex
    xml = zipfile.ZipFile(next(run.out_dir.glob("*.docx"))).read("word/document.xml").decode("utf-8")
    assert 'descr="Sales rise from 2 to 9 &quot;units&quot;."' in xml
    # Only what began as the system's draft is declared; a person's own text is not.
    assert "People confirmed or corrected the text alternative of 1 figure that the system had drafted." in md


def test_an_export_names_the_sections_whose_pictures_carry_only_their_caption(book_with_figures) -> None:
    """Issue #480: a picture without a confirmed text alternative (a draft, or none) is printed with
    its caption as the alternative text, and the export says so, naming its section."""
    work, run = book_with_figures
    files = {p.stem: p for p in (run.out_dir / "sections").glob("*.md")}
    where: dict[str, str] = {}  # figure -> the section of its first placement, in document order
    for key in sort_keys(files):
        for figure in placed_ids(files[key].read_text(encoding="utf-8")):
            where.setdefault(figure, section_number(key))
    assert len(where) > 1  # the fixture places more than one: a confirmed one and drafts
    first, *others = sorted(where)
    alts = {first: {"alt": "A person confirmed this one.", "state": "confirmed", "drafted": True, "source": "authors"}}
    alts |= {k: {"alt": "A draft nobody checked.", "state": "drafted", "drafted": True, "source": "authors"} for k in others}
    (run.out_dir / "figure_alts.json").write_text(json.dumps({"figures": alts}), encoding="utf-8")
    # A drafted figure placed again in a later section that has no unconfirmed figure of its own:
    # printed (and counted) once, at its first placement, so that section is not named.
    unconfirmed_in = {where[k] for k in others}
    order = sort_keys(files)
    later = [k for k in order[order.index(next(k for k in order if section_number(k) == where[others[0]])) + 1 :]
             if section_number(k) not in unconfirmed_in]
    assert later, "the fixture needs a later section without an unconfirmed figure"
    again = files[later[-1]]
    again.write_text(again.read_text(encoding="utf-8") + f"\n\n![Again](fig:{others[0]})\n", encoding="utf-8")

    def warnings(export) -> list[str]:
        return [line for line in export.lines if "Alt text not confirmed" in line]

    def named(line: str) -> set[str]:
        match = re.search(r"in sections? (.+?) \(\d+ figures?\)", line)
        assert match, line
        return set(re.split(r", | and ", match.group(1)))

    export = _run(work, FakeLLM(), outline="generate", resume=True, output_format="markdown")
    assert export.exit_code == 0, export.text
    md = next(p for p in run.out_dir.glob("*.md") if p.name != "README.md").read_text(encoding="utf-8")
    assert "A draft nobody checked." not in md and "![A person confirmed this one.](figures/" in md
    (line,) = warnings(export)
    assert f"({len(others)} figure" in line and named(line) == {where[k] for k in others}, line

    # Every one confirmed: no warning. None at all (a book never described): every one named.
    for entry in alts.values():
        entry["state"] = "confirmed"
    (run.out_dir / "figure_alts.json").write_text(json.dumps({"figures": alts}), encoding="utf-8")
    assert not warnings(_run(work, FakeLLM(), outline="generate", resume=True, output_format="markdown"))
    (run.out_dir / "figure_alts.json").unlink()
    (line,) = warnings(_run(work, FakeLLM(), outline="generate", resume=True, output_format="markdown"))
    assert f"({len(where)} figure" in line and named(line) == set(where.values()), line


@pytest.mark.parametrize("language", ["en", "cs"])
def test_the_statement_sentence(language: str) -> None:
    use = AiUse.from_json({"sections": 2, "drafted": 2, "alts": 4, "alts_confirmed": 3})
    text = " ".join(statement_markdown(use, language=language))
    one = " ".join(statement_markdown(AiUse.from_json({"sections": 2, "alts": 1, "alts_confirmed": 1}), language=language))
    none = " ".join(statement_markdown(AiUse.from_json({"sections": 2, "drafted": 2, "alts": 4}), language=language))
    if language == "en":
        assert "People confirmed or corrected the text alternatives of 3 figures that the system had drafted." in text
        assert "People confirmed or corrected the text alternative of 1 figure that the system had drafted." in one
        assert "text alternative" not in none  # unconfirmed drafts are not printed, so not declared
    else:
        assert "Lidé potvrdili nebo opravili textové alternativy 3 obrázků, které navrhl systém." in text
        assert "Lidé potvrdili nebo opravili textovou alternativu 1 obrázku, kterou navrhl systém." in one
        assert "textov" not in none


@pytest.mark.parametrize(("raw", "clean"), [
    ("Graf s rostoucí křivkou tržeb.", "Graf s rostoucí křivkou tržeb."),
    ("Figure shows that sales rise.", "Figure shows that sales rise."),
    ("Odpovědi zní „Ano“ a „Ne“", "Odpovědi zní „Ano“ a „Ne“"),
    ('Labels read "Yes"', 'Labels read "Yes"'),
    ("„Tři kroky procesu.“", "Tři kroky procesu."),
    ("Sales rise [kb_report_p2] in lanes (fig:fig_a) [fig:fig_b].", "Sales rise in lanes."),
    ("Rates rise (see [kb_report_p2]).", "Rates rise."),
    ("Rates rise ([kb_report_p2]; [web_x_1]) here.", "Rates rise here."),
    ("Ratio 3 : 1 , as drawn", "Ratio 3 : 1 , as drawn"),  # a person's spacing is theirs
])
def test_clean_alt_keeps_meaning(raw: str, clean: str) -> None:
    assert clean_alt(raw) == clean


@requires_pandoc
def test_hard_characters_are_escaped_in_every_export(book_with_figures) -> None:
    work, run = book_with_figures
    placed = sorted({f for p in (run.out_dir / "sections").glob("*.md") for f in placed_ids(p.read_text(encoding="utf-8"))})
    hard = r"Podíl 50 % # $x$ {a} „uvozovky“ [0, 1] [kb_report_p2] \\ \input{x} end\\"
    (run.out_dir / "figure_alts.json").write_text(json.dumps({"figures": {placed[0]: {
        "alt": hard, "state": "confirmed", "drafted": False, "source": "authors"}}}), encoding="utf-8")
    export = _run(work, FakeLLM(), "--export-docx", outline="generate", resume=True, output_format="latex")
    assert export.exit_code == 0, export.text
    tex = next(run.out_dir.glob("*.tex")).read_text(encoding="utf-8")
    line = next(l for l in tex.splitlines() if "alt={" in l and "Podíl" in l)
    assert "width=" in line and r"\input{x}" not in line and r"\%" in line and r"\#" in line and "kb_report" not in line
    xml = zipfile.ZipFile(next(run.out_dir.glob("*.docx"))).read("word/document.xml").decode("utf-8")
    assert "Podíl 50 % # $x$ {a} „uvozovky“ [0, 1]" in xml and "kb_report" not in xml
    md_run = _run(work, FakeLLM(), outline="generate", resume=True, output_format="markdown")
    assert md_run.exit_code == 0, md_run.text
    md = next(p for p in run.out_dir.glob("*.md") if p.name != "README.md").read_text(encoding="utf-8")
    assert "![Podíl 50 % # $x$ {a} „uvozovky“ &#91;0, 1&#93;" in md and "end&#92;&#92;](figures/" in md


def test_a_second_draft_keeps_people_s_words_and_a_fresh_run_drops_old_drafts(book_with_figures) -> None:
    work, run = book_with_figures
    placed = sorted({f for p in (run.out_dir / "sections").glob("*.md") for f in placed_ids(p.read_text(encoding="utf-8"))})
    first = placed[0]
    (run.out_dir / "figure_alts.json").write_text(json.dumps({"figures": {first: {
        "alt": "Mine.", "state": "confirmed", "drafted": False, "source": "authors"}}}), encoding="utf-8")
    again = _run(work, FakeLLM(), "--draft-alt-texts", outline="generate", resume=True)
    assert again.exit_code == 0, again.text
    assert load_alts(run.out_dir)[first]["alt"] == "Mine."
    asked = _run(work, FakeLLM(), "--draft-alt-texts", "--figure-keys", first, outline="generate", resume=True)
    assert asked.exit_code == 0 and load_alts(run.out_dir)[first]["alt"] != "Mine."
    # The engine's own drafts go with a fresh run; the authors' stay.
    alts = load_alts(run.out_dir)
    alts[placed[-1]] = {"alt": "Authors'.", "state": "drafted", "drafted": True, "source": "authors"}
    (run.out_dir / "figure_alts.json").write_text(json.dumps({"figures": alts}), encoding="utf-8")
    fresh = _run(work, FakeLLM(), outline="generate", output_format="markdown", vision=False)
    assert fresh.exit_code == 0, fresh.text
    assert {k: v["alt"] for k, v in load_alts(run.out_dir).items()} == ({placed[-1]: "Authors'."} if placed[-1] != first else {})


def test_an_unconfirmed_draft_is_not_printed_and_the_statement_counts_only_printed_ones(book_with_figures) -> None:
    work, run = book_with_figures
    placed = sorted({f for p in (run.out_dir / "sections").glob("*.md") for f in placed_ids(p.read_text(encoding="utf-8"))})
    alts = {k: {"alt": "A confirmed draft.", "state": "confirmed", "drafted": True} for k in placed}
    alts[placed[0]] = {"alt": "An unchecked draft.", "state": "drafted", "drafted": True}
    alts["fig_not_placed_anywhere"] = {"alt": "Nowhere.", "state": "confirmed", "drafted": True}
    (run.out_dir / "figure_alts.json").write_text(json.dumps({"figures": alts}), encoding="utf-8")
    facts = work / "ai_use.json"
    facts.write_text(json.dumps({"sections": 3, "drafted": 3}), encoding="utf-8")
    export = _run(work, FakeLLM(), "--ai-use", str(facts), outline="generate", resume=True, output_format="markdown")
    assert export.exit_code == 0, export.text
    md = next(p for p in run.out_dir.glob("*.md") if p.name != "README.md").read_text(encoding="utf-8")
    assert "An unchecked draft" not in md  # the caption stands in, as for a figure without one
    n = len(placed) - 1
    if n:
        assert f"of {n} figure{'s' if n > 1 else ''} that the system had drafted." in md
        assert "![A confirmed draft.](figures/" in md
    else:
        assert "that the system had drafted" not in md
    (run.out_dir / "figure_alts.json").write_text("[not json", encoding="utf-8")
    broken = _run(work, FakeLLM(), outline="generate", resume=True, output_format="markdown")
    assert broken.exit_code == 0, broken.text


@pytest.mark.parametrize(("captioned", "line"), [
    ([("2-2", "a")], "Alt text not confirmed in section 2.2 (1 figure): exported with its caption as the alternative text."),
    ([("1-1", "a"), ("2-1", "b")], "Alt text not confirmed in sections 1.1 and 2.1 (2 figures): exported with their captions as the alternative text."),
    ([("2-2", "a"), ("2-2", "b")], "Alt text not confirmed in section 2.2 (2 figures): exported with their captions as the alternative text."),
    ([("1-2", "a"), ("2-1", "b"), ("3-4", "c")], "Alt text not confirmed in sections 1.2, 2.1 and 3.4 (3 figures): exported with their captions as the alternative text."),
    ([(str(i), f"f{i}") for i in range(1, 23)], "Alt text not confirmed in sections " + ", ".join(str(i) for i in range(1, 20)) + " and 3 more (22 figures): exported with their captions as the alternative text."),
    ([], ""),
])
def test_captioned_warning(captioned: list[tuple[str, str]], line: str) -> None:
    assert captioned_warning(captioned) == line
