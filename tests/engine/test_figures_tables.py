"""Table pictures rebuilt as tables (`engine.figures.tables`, issue #264): the
checks that confirm every cell, the fall-back to the picture, offers and the
rendering under the tables' own numbering."""

from __future__ import annotations

from pathlib import Path

import pytest

import figure_fixtures as fx
from engine.assemble.figures import FigureRenderer
from engine.config import LLMSettings
from engine.events import MemorySink
from engine.figures.describe import FigureDescriber
from engine.figures.kb import RunFigure, RunFigures
from engine.figures.mine import SourceFigures, mine_source
from engine.figures.select import Offer, describe_offers
from engine.figures.tables import normalise_rows, too_large
from engine.figures.types import FigureRecord
from engine.llm.client import LLMClient
from engine.llm.usage import UsageLedger
from fake_llm import FakeLLM
from helpers import requires_pandoc

ROWS = [["Discipline", "View on AI"], ["Economics", "Productivity – better systems"], ["Computer Science", "Capabilities"]]


def test_rows_are_normalised_and_checked_for_size() -> None:
    assert normalise_rows([[" a\n b ", "c"], ["", ""], ["d"]]) == [["a b", "c"], ["d", ""]]
    assert too_large(ROWS) == "" and too_large([["only a header"]]) == "not a table"
    assert too_large([["h"] * 7, ["c"] * 7]).startswith("too large") and too_large([["h"], ["x" * 501]]) == "a cell too long"
    assert normalise_rows([["• Human-Centered Design", "✓"]]) == [["• Human-Centered Design", "✓"]]  # printed as read


def test_cells_are_compared_as_content_and_the_first_reading_is_printed() -> None:
    """Issue #333: typographic variants are no disagreement; anything that can change a value is."""
    from engine.figures.tables import same_table

    first = [["• Name", "Note"], ["“Bad” email", "it’s 10 500 – 12 000"], ["TOUCH-SCREENS?", "Products/ Services"]]
    second = [["Name", "Note"], ['"Bad" email', "it's 10500 - 12000"], ["TOUCH- SCREENS?", "Products/Services"]]
    assert same_table(first, second) == first and same_table(second, first) == second
    for a, b in [
        ("1,000", "1000"), ("1.5", "15"), ("1 5", "15"), ("A-B", "AB"), ("0.39%", "0.39"), ("Lead", "Leads"),
        ("0.5 100", "0.5100"), ("✓", ""), ("✓✓", "✓"), ("●", "○"), ("■", "□"), ("● High", "○ High"),
    ]:
        assert same_table([["h", "v"], ["x", a]], [["h", "v"], ["x", b]]) is None, (a, b)


def test_a_caption_row_read_by_one_model_is_left_out_but_a_note_is_not() -> None:
    from engine.figures.tables import difference, same_table

    caption = ["Table A. Workplace competencies, SCANS, 1991", ""]
    assert same_table([caption, *ROWS], ROWS) == ROWS and same_table(ROWS, [caption, *ROWS]) == ROWS
    for header in ("TABLE 2: Results", "Table IV", "Tabulka 3.1 Výsledky"):
        assert same_table([[header, ""], *ROWS], ROWS) == ROWS, header
    for group in ("Tablet usage by age", "Tables", "Tableau software", "Exhibition hall", "Table tennis"):
        assert same_table([[group, ""], *ROWS], ROWS) is None, group  # a real group row is no caption
    note = ["NOTE: Competencies in italic type are often attributed to deep disciplinary knowledge.", ""]
    assert same_table([*ROWS, note], ROWS) is None and difference([*ROWS, note], ROWS) == "rows 4 vs 3"
    assert difference(ROWS, [ROWS[0], ROWS[1], ["Computer Science", "Capability"]]) == "1 of 6 cells"
    assert difference(ROWS, [row + [""] for row in ROWS]) == "columns 2 vs 3"


def test_a_table_with_math_stays_a_picture() -> None:
    assert too_large([["Effect", "Shock"], ["manemp", "$\\hat{\\theta}_m > 0$"]]) == "math"
    assert too_large([["Effect", "Shock"], ["manemp", "\\alpha"]]) == "math"
    for formula in ("\\(x^2\\)", "\\[a\\]", "a_{ij}", "x^{2}"):
        assert too_large([["Effect", "Shock"], ["manemp", formula]]) == "math", formula
    assert too_large([["Item", "Price"], ["Tea", "$5 and $10"]]) == ""  # money, no formula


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


def _fake(second: list[list[str]] | None = None) -> FakeLLM:
    def transcribe(call):  # noqa: ANN001, ANN202
        return {"rows": second if (second is not None and call.model == "m-check") else ROWS}

    return FakeLLM(overrides={
        "FigureDescription": lambda call: {"kind": "table", "description": "A table of views.", "useful": True},
        "TableTranscription": transcribe,
    })


@pytest.mark.parametrize(("check_model", "second", "check", "reason"), [
    ("m-check", None, "models", ""),  # two models agree
    ("m-check", [["Discipline", "View on AI"], ["Economics", "Productivity"]], "", "picture: the check model read it differently (rows 3 vs 2)"),
    (None, None, "", "picture: no check model"),
])
async def test_a_table_picture_is_rebuilt_only_when_a_second_reading_confirms_every_cell(
    mined: SourceFigures, tmp_path: Path, check_model: str | None, second: list[list[str]] | None, check: str, reason: str,
) -> None:
    fake = _fake(second)
    describer = FigureDescriber(_llm(fake, tmp_path, table_check_model=check_model), cache_dir=tmp_path / "cache")
    outcome = await describer.describe(mined)
    for record in mined.kept:
        assert record.kind == "table"
        assert (record.table == ROWS) == bool(check) and record.table_check == check
        assert record.extra.get("table", "") == reason
    assert outcome.tables is not None
    assert (outcome.tables.rebuilt if check else outcome.tables.pictures) == {(check or reason.removeprefix("picture: ").split(" (")[0]): len(mined.kept)}
    assert {c.model for c in fake.chat_calls("TableTranscription")} == ({"m-vision", "m-check"} if check_model else {"m-vision"})
    # Each reading is cached: a second pass asks nothing.
    for record in mined.kept:
        record.table, record.table_check = [], ""
    again = FakeLLM()
    await FigureDescriber(_llm(again, tmp_path, table_check_model=check_model), cache_dir=tmp_path / "cache").describe(mined)
    assert not again.chat_calls("TableTranscription") and all((r.table == ROWS) == bool(check) for r in mined.kept)


def _table_run(tmp_path: Path, rows: list[list[str]]) -> tuple[RunFigures, str]:
    asset = tmp_path / "t.png"
    asset.write_bytes(fx.logo_png())
    figure = "fig_x_pdf_00000000_page_3_1"
    record = FigureRecord(
        id=figure, source_id="x_pdf_00000000", rel_path="x.pdf", locator="page", number=3, index=1, asset="t.png",
        width=1200, height=600, sha256="1" * 64, phash="0" * 16, origin="raster", label="Table 1", caption="Views of AI",
        kind="table", credit_key="kb_x_pdf_00000000_page_3", table=rows, table_check="models" if rows else "",
    )
    return RunFigures({figure: RunFigure(record, asset, tmp_path / "x.pdf")}), figure


@pytest.mark.parametrize(("language", "label", "ref"), [("cs", "Tabulka 2.1", "Tab.\u00a02.1"), ("en", "Table 2.1", "Tab.\u00a02.1")])
def test_a_rebuilt_table_prints_as_a_table_under_its_own_numbers(tmp_path: Path, language: str, label: str, ref: str) -> None:
    run, table = _table_run(tmp_path, [["A", "B|c"], ["1 $", "*2*"]])
    body = f"[fig:{table}] lists them.\n\n![Pohledy na AI](fig:{table})"
    renderer = FigureRenderer(run, language)
    renderer.number_sections([("2.1", 2, body)])
    text = renderer.render(body, "2.1")
    assert text.startswith(f"{ref} lists them.")
    assert f"*{label}: Pohledy na AI.*" in text and "| A | B\\|c |\n|---|---|\n| 1 \\$ | \\*2\\* |" in text
    assert "figures/" not in text and renderer.copy_assets(tmp_path / "out") == []  # no picture printed or copied
    latex = FigureRenderer(run, language, mode="latex")
    latex.number_sections([("2.1", 2, body)])
    assert f"| A | B\\|c |\n|---|---|\n| 1 \\$ | \\*2\\* |\n\nTable: {label}: Pohledy na AI." in latex.render(body, "2.1")


@requires_pandoc
def test_cells_survive_pandoc_into_latex_and_docx_as_written(tmp_path: Path) -> None:
    """Review of #282: `\\[` is display math in the LaTeX build; brackets, backslashes, ampersands
    and markup characters must reach the PDF/DOCX exactly as the source printed them."""
    import subprocess

    from engine.figures.markers import table_markdown

    cells = [["Ref", "Note"], ["[1] Smith & Co", "a\\b *x* $5 --flag <tag> 50%"]]
    text = table_markdown(cells)
    latex = subprocess.run(
        ["pandoc", "--from=markdown+tex_math_dollars+tex_math_single_backslash+pipe_tables", "--to=plain"],
        input=text, capture_output=True, text=True, check=True,
    ).stdout
    assert "[1] Smith & Co" in latex and "a\\b *x* $5" in latex and "<tag> 50%" in latex


def test_a_table_placed_inside_a_sentence_prints_as_a_block_of_its_own(tmp_path: Path) -> None:
    run, table = _table_run(tmp_path, ROWS)
    body = f"See ![Views](fig:{table}) right here."
    renderer = FigureRenderer(run, "en")
    renderer.number_sections([("1.1", 1, body)])
    text = renderer.render(body, "1.1")
    assert "| Computer Science | Capabilities |\n\n" in text and text.endswith("right here.")


def test_tables_and_figures_count_separately(tmp_path: Path) -> None:
    run, table = _table_run(tmp_path, ROWS)
    picture_run, picture = _table_run(tmp_path, [])  # a table kept as its picture is a figure
    asset = tmp_path / "f.png"
    asset.write_bytes(fx.logo_png())
    other = FigureRecord(
        id="fig_y_pdf_00000000_page_1_1", source_id="y_pdf_00000000", rel_path="y.pdf", locator="page", number=1, index=1, asset="f.png",
        width=800, height=600, sha256="2" * 64, phash="0" * 16, origin="vector", caption="A chart",
    )
    merged = RunFigures({**run.figures, other.id: RunFigure(other, asset, tmp_path / "y.pdf")})
    body = f"![a](fig:{other.id})\n\n![b](fig:{table})"
    renderer = FigureRenderer(merged, "en")
    renderer.number_sections([("1.1", 1, body)])
    assert renderer.numbers == {other.id: "1.1", table: "1.1"}
    text = renderer.render(body, "1.1")
    assert "*Figure 1.1: a.*" in text and "*Table 1.1: b.*" in text
    as_picture = FigureRenderer(picture_run, "en")
    as_picture.number_sections([("1.1", 1, f"![b](fig:{picture})")])
    assert "*Figure 1.1: b.*" in as_picture.render(f"![b](fig:{picture})", "1.1")


def test_offers_show_a_rebuilt_table_with_its_cells_and_a_picture_otherwise(tmp_path: Path) -> None:
    run, table = _table_run(tmp_path, ROWS)
    figure = run.get(table)
    assert figure is not None and figure.offerable and figure.is_table
    listing = describe_offers([Offer(figure, 0.7)])
    assert "kind=table, printed as a table of 3 rows" in listing and "| Economics | Productivity – better systems |" in listing
    picture_run, picture = _table_run(tmp_path, [])
    as_picture = picture_run.get(picture)
    assert as_picture is not None and as_picture.offerable and not as_picture.is_table
    assert "kind=table " in describe_offers([Offer(as_picture, 0.7)]) and "Its cells" not in describe_offers([Offer(as_picture, 0.7)])


def test_no_pass_may_change_or_drop_a_markdown_table() -> None:
    """Issue #264: a table's cells come from a source. `LeafText.offer`, the one way a late pass
    (whole rewrite, length, consistency) replaces a text, refuses a candidate that alters one."""
    from engine.pipeline.passes import LeafText, keeps_tables, markdown_tables

    body = "Intro.\n\n| A | B |\n|---|---|\n| 1 | 2 |\n\n```\n| not | a table |\n|---|---|\n```\n\nEnd."
    assert markdown_tables(body) == [(("A", "B"), ("1", "2"))]
    assert keeps_tables(body, body.replace("| 1 | 2 |\n", "|1|2|\n").replace("|---|---|", "|:--|--:|"))  # spacing, alignment
    quoted = "> | A | B |\n> |---|---|\n> | 1 | 2 |"
    assert markdown_tables(quoted) == [(("A", "B"), ("1", "2"))] and not keeps_tables(quoted, quoted.replace("2", "3"))
    text = LeafText(body)
    assert not text.offer(body.replace("| 1 | 2 |", "| 1 | 3 |")) and text.body == body  # a cell changed
    assert not text.offer("Intro.\n\nEnd.")  # the table dropped
    assert text.offer(body.replace("End.", "The end.")) and text.body.endswith("The end.")


async def test_the_vision_model_is_no_check_of_itself(mined: SourceFigures, tmp_path: Path) -> None:
    fake = _fake()
    await FigureDescriber(_llm(fake, tmp_path, table_check_model="m-vision"), cache_dir=tmp_path / "cache").describe(mined)
    assert all(not r.table and r.extra["table"] == "picture: no check model" for r in mined.kept)
    assert {c.model for c in fake.chat_calls("TableTranscription")} == {"m-vision"}


def test_two_readings_agree_when_only_a_cells_second_line_was_read_as_a_row() -> None:
    from engine.figures.tables import same_table

    one_row = [["Discipline", "View"], ["Economics", "Productivity Sector productivity"], ["CS", "Capabilities"]]
    split = [["Discipline", "View"], ["Economics", "Productivity"], ["", "Sector productivity"], ["CS", "Capabilities"]]
    assert same_table(split, one_row) == one_row and same_table(one_row, split) == one_row
    assert same_table(one_row, [["Discipline", "View"], ["Economics", "Productivity"], ["CS", "Capability"]]) is None
    grouped = [["Group", "Item"], ["A", "one"], ["", "two"]]  # read alike by both: kept as read
    assert same_table(grouped, [row[:] for row in grouped]) == grouped
    # Joining would put two numbers into one cell: those rows are real, the readings differ.
    numbers = [["Name", "Value"], ["A", "1"], ["", "2"]]
    assert same_table(numbers, [["Name", "Value"], ["A", "1 2"]]) is None
