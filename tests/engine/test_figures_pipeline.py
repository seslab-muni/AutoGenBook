"""Figures through a whole book run (fake LLM): mined from the KB, offered to
the writer, validated, numbered, captioned, credited through the citation
step, and written to the Markdown, its zip bundle and the LaTeX source."""

from __future__ import annotations

import asyncio
import json
import re
import zipfile
from pathlib import Path

import pytest

import figure_fixtures as fx
from engine.assemble.figures import FigureRenderer
from engine.figures.kb import KB_FIGURES, RunFigure, RunFigures
from engine.figures.markers import check_figures, drop_lone_references, placed_ids, tidy_references
from engine.figures.types import FigureRecord
from fake_llm import FakeLLM
from helpers import api_run, make_work_dir, requires_pandoc

FIG = "fig_x_pdf_00000000_page_2_1"


# ------------------------------------------------------------------ markers
def test_check_figures_moves_validates_and_drops() -> None:
    body = (
        "Services grow ![A chart [kb_a_page_1_1]](fig:ok) as the data show.\n\n"
        "As [fig:ok] shows, and (see [fig:ghost]) too.\n\n"
        "![Invented](fig:ghost)\n\n![Again](fig:ok)\n\n`![code](fig:ghost)`"
    )
    result = check_figures(body, {"ok"})
    assert result.body == (
        "Services grow as the data show.\n\n![A chart](fig:ok)\n\n"
        "As [fig:ok] shows, and too.\n\n`![code](fig:ghost)`"
    )
    assert result.placed == ["ok"] and result.referenced == ["ok"] and set(result.removed) == {"ghost", "ok"}


def test_every_placed_figure_is_referred_to_in_the_prose() -> None:
    """Close-out item 4b: a figure the text never names gets `([fig:id])` at the end of the
    paragraph that introduces it, inside its final punctuation (renders "... (obr. 1.2)."); one
    already referred to, or with no prose paragraph before it, is left alone."""
    body = (
        "Servisní systém propojuje lidi, technologie a informace [kb_a_page_3].\n\n"
        "![Schéma servisního systému](fig:one)\n\n"
        "Jak ukazuje [fig:two], data tečou oběma směry.\n\n![Toky dat](fig:two)\n\n"
        "## Shrnutí\n\n![Bez úvodu](fig:three)\n\n"
        "Citát končí uvozovkami: „hodnota se spoluvytváří.“\n\n![Citát](fig:four)"
    )
    result = check_figures(body, {"one", "two", "three", "four"})
    assert "informace [kb_a_page_3] ([fig:one]).\n\n![Schéma" in result.body
    assert result.body.count("[fig:two]") == 1 and "[fig:three]" not in result.body
    assert "„hodnota se spoluvytváří.“ ([fig:four])\n\n![Citát]" in result.body  # after a closing quote
    assert result.inserted == ["one", "four"]


@pytest.mark.parametrize(("before", "takes"), [
    ("Příklad:\n```\ncode\n```", False),
    ("Vztah:\n\n$$\nx=1\n$$", False),
    ("> hodnota se spoluvytváří.", False),
    ("Text.\n## Nadpis", False),
    ("::: note\ntext\n:::", False),
    ("Text\n\n---", False),
    ("| a | b |\n|---|---|", False),
    ("A tak dále..", True),
    ("- první\n- druhý", True),
    ("$x$ je proměnná.", True),
])
def test_a_reference_goes_only_into_a_prose_paragraph(before: str, takes: bool) -> None:
    """Review of #254: never into a code fence, display math, quote, heading, div, rule or
    table (that would break the block); idempotent on a second pass."""
    result = check_figures(f"{before}\n\n![c](fig:a)", {"a"})
    assert result.inserted == (["a"] if takes else [])
    again = check_figures(result.body, {"a"})
    assert again.body == result.body and again.inserted == []


def test_references_to_figures_placed_elsewhere_survive() -> None:
    result = check_figures("Compare [fig:other] with this.", set(), placed_elsewhere={"other"})
    assert result.body == "Compare [fig:other] with this." and not result.removed


def test_a_placement_saved_by_another_section_wins() -> None:
    """Two concurrent drafts were both offered FIG; the first saved one placed it.
    The later text loses its placement but keeps its references (issue #187)."""
    body = f"As [fig:{FIG}] shows.\n\n![c](fig:{FIG})"
    result = check_figures(body, {FIG} - {FIG}, placed_elsewhere={FIG})
    assert result.removed == [FIG] and placed_ids(result.body) == [] and f"[fig:{FIG}]" in result.body


def test_markers_do_not_look_like_citations() -> None:
    from engine.assemble.citations import CitationIndex, find_citations

    assert find_citations("x [fig:a_b] ![c](fig:a_b) [kb_a_page_1_1]", CitationIndex()) [0].keys == ["kb_a_page_1_1"]


# ------------------------------------------------------------------ render
def _run_figures(tmp_path: Path, *, credit: bool = True) -> RunFigures:
    asset = tmp_path / "a.png"
    asset.write_bytes(fx.logo_png())
    record = FigureRecord(
        id=FIG, source_id="x_pdf_00000000", rel_path="x.pdf", locator="page", number=2, index=1, asset="a.png",
        width=1200, height=600, sha256="0" * 64, phash="0" * 16, origin="vector", label="Figure 3", caption="Growth of services",
        credit_key="kb_x_pdf_00000000_page_2_1",
    )
    return RunFigures({FIG: RunFigure(record, asset, tmp_path / "x.pdf", credit=credit)})


@pytest.mark.parametrize(("language", "label", "ref", "source"), [("cs", "Obrázek 2.1", "Obr. 2.1", "Zdroj:"), ("en", "Figure 2.1", "Fig. 2.1", "Source:")])
def test_renderer_numbers_labels_and_credits(tmp_path: Path, language: str, label: str, ref: str, source: str) -> None:
    renderer = FigureRenderer(_run_figures(tmp_path), language)
    body = f"[fig:{FIG}] shows it.\n\n![Růst služeb](fig:{FIG})\n\n![Lost](fig:fig_unknown_1)"
    renderer.number_sections([("1.1", 1, "no figures"), ("2.1", 2, body)])
    text = renderer.render(body, "2.1")
    assert text.startswith(f"{ref} shows it.")
    assert f"![Růst služeb](figures/{FIG}.png)\n\n*{label}: Růst služeb.* {source} [kb_x_pdf_00000000_page_2_1]" in text
    assert renderer.missing == [("2.1", "fig_unknown_1")]
    latex = FigureRenderer(_run_figures(tmp_path), language, mode="latex")
    latex.number_sections([("2.1", 2, body)])
    assert f"![{label}: Růst služeb. {source} [kb_x_pdf_00000000_page_2_1]](figures/{FIG}.png){{width=90%}}" in latex.render(body, "2.1")


def test_own_work_has_no_credit_and_an_empty_caption_falls_back(tmp_path: Path) -> None:
    renderer = FigureRenderer(_run_figures(tmp_path, credit=False), "en", per_chapter=False)
    body = f"![](fig:{FIG})"
    renderer.number_sections([("1", 1, body)])
    assert renderer.render(body, "1").endswith("*Figure 1: Growth of services.*")


def test_excluded_or_imageless_figures_are_not_printed(tmp_path: Path) -> None:
    """A user may exclude a figure after a run placed it (the API stages no
    image for it): resume and export runs drop the figure and its references."""
    body = f"As [fig:{FIG}] shows.\n\n![Growth](fig:{FIG})"
    excluded = _run_figures(tmp_path)
    excluded.figures[FIG].record.excluded = True
    imageless = _run_figures(tmp_path)
    imageless.figures[FIG].asset_path = tmp_path / "gone.png"
    for run in (excluded, imageless):
        renderer = FigureRenderer(run, "en")
        renderer.number_sections([("1", 1, body)])
        assert not renderer.numbers and "fig" not in renderer.render(body, "1").lower()


# ------------------------------------------------------------- whole run
@pytest.fixture
def figure_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    fx.every_figure_fits(monkeypatch)  # matching itself: `test_select_*` below
    work = make_work_dir(tmp_path, with_kb=False)
    (work / "kb" / "src1").mkdir(parents=True)
    fx.make_pdf(work / "kb" / "src1" / "report.pdf")
    fx.make_image(work / "kb" / "src1" / "service-blueprint.png")
    fake = FakeLLM()
    run = api_run(work, fake, output_format="markdown", audit_book=True)
    assert run.exit_code == 0, run.text
    return run, fake


def test_book_run_places_numbers_and_credits_figures(figure_run) -> None:
    run, fake = figure_run
    out = run.out_dir
    figures = json.loads((out / KB_FIGURES).read_text(encoding="utf-8"))["figures"]
    assert {f["locator"] for f in figures} >= {"page", "image"}
    sections = {p.stem: p.read_text(encoding="utf-8") for p in (out / "sections").glob("*.md")}
    placed = {key: placed_ids(text) for key, text in sections.items() if placed_ids(text)}
    assert placed, "no section placed a figure"
    all_placed = [f for ids in placed.values() for f in ids]
    assert len(all_placed) == len(set(all_placed))  # never one figure twice in a book
    writer_prompts = [c.user for c in fake.chat_calls("SectionDraft")]
    assert any("Figures you may place" in p and "[fig:fig_" in p for p in writer_prompts)
    # The reviewer judges a placed figure against its listing, not against the excerpts.
    reviews = [c.user for c in fake.chat_calls("SectionReview")]
    assert any("Figures the draft places" in p and "[fig:fig_" in p for p in reviews)
    [md_path] = [p for p in out.glob("*.md") if p.name != "README.md"]
    md = md_path.read_text(encoding="utf-8")
    assert "](fig:" not in md and "[fig:" not in md  # every marker rendered
    assert "*Figure 1.1:" in md or "*Figure 2.1:" in md
    # The credit is a citation in the document's style (ISO 690 numeric: "(1, p. 2)"; "[1, p. 2]" without pandoc).
    assert re.search(r"Source: [(\[]\d+, p\.", md) and "Fig. " in md
    for figure_id in all_placed:
        assert (out / "figures").glob(f"{figure_id}.*")
    with zipfile.ZipFile(md_path.with_suffix(".zip")) as bundle:
        names = bundle.namelist()
    assert md_path.name in names and any(n.startswith("figures/") for n in names)
    audit = json.loads((out / "audit_report.json").read_text(encoding="utf-8")) if (out / "audit_report.json").exists() else {"findings": []}
    assert not [f for f in audit.get("findings", []) if f.get("code") == "MISSING_FIGURE"]


def test_a_figure_the_draft_only_refers_to_is_placed_with_a_caption(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The writer refers to an offered figure but writes no placement paragraph
    (issue #264): one caption request in the book's language places it right
    after the paragraph that refers to it."""
    from responders import section_draft

    fx.every_figure_fits(monkeypatch)

    def refers_only(call):  # noqa: ANN001, ANN202
        out = section_draft(call)
        out["body_markdown"] = re.sub(r"\n\n!\[[^\]]*\]\(fig:[A-Za-z0-9_]+\)", "", out["body_markdown"])
        return out

    def captions(call):  # noqa: ANN001, ANN202
        ids = re.findall(r"^\[fig:([A-Za-z0-9_]+)\]", call.user, re.MULTILINE)
        # Ids as models sometimes return them: in the listing's brackets.
        return {"captions": [{"id": f"[fig:{i}]", "caption": "What the chart shows here"} for i in ids]}

    work = make_work_dir(tmp_path, with_kb=False)
    (work / "kb" / "src1").mkdir(parents=True)
    fx.make_pdf(work / "kb" / "src1" / "report.pdf")
    fake = FakeLLM(overrides={"SectionDraft": refers_only, "FigureCaptions": captions})
    run = api_run(work, fake, output_format="markdown")
    assert run.exit_code == 0, run.text
    requests = fake.chat_calls("FigureCaptions")
    assert requests and all("Paragraph that refers to it" in c.user and "The trend is visible in [fig:" in c.user for c in requests)
    sections = [p.read_text(encoding="utf-8") for p in (run.out_dir / "sections").glob("*.md")]
    placed = [text for text in sections if "![What the chart shows here](fig:" in text]
    assert placed
    for text in placed:
        figure_id = placed_ids(text)[0]
        paragraphs = text.split("\n\n")
        at = paragraphs.index(f"![What the chart shows here](fig:{figure_id})")
        assert f"[fig:{figure_id}]" in paragraphs[at - 1]  # right after the paragraph that refers to it


def test_a_figure_left_without_a_caption_stays_out_with_a_warning(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from responders import section_draft

    fx.every_figure_fits(monkeypatch)

    def refers_only(call):  # noqa: ANN001, ANN202
        out = section_draft(call)
        out["body_markdown"] = re.sub(r"\n\n!\[[^\]]*\]\(fig:[A-Za-z0-9_]+\)", "", out["body_markdown"])
        return out

    work = make_work_dir(tmp_path, with_kb=False)
    (work / "kb" / "src1").mkdir(parents=True)
    fx.make_pdf(work / "kb" / "src1" / "report.pdf")
    fake = FakeLLM(overrides={"SectionDraft": refers_only, "FigureCaptions": lambda call: {"captions": [{"id": "fig_unasked_1", "caption": "x"}]}})
    run = api_run(work, fake, output_format="markdown")
    assert run.exit_code == 0, run.text
    assert "no caption for figure(s) referred to but not placed" in run.text
    sections = [p.read_text(encoding="utf-8") for p in (run.out_dir / "sections").glob("*.md")]
    assert not any("fig:" in text for text in sections)  # neither placed nor left as a dangling reference


def test_place_after_references_puts_each_figure_after_its_first_reference() -> None:
    from engine.figures.markers import place_after_references, referring_paragraph

    text = "Intro.\n\nAs [fig:a] shows, x.\nMore.\n\n`[fig:b]` is code, [fig:b] is not.\n\n![Kept](fig:c) [fig:c]\n\nEnd [fig:a]."
    out = place_after_references(text, {"a": "Cap A", "b": "Cap [kb_x] B", "c": "Again", "d": "Never referred to", "e": " "})
    assert out == (
        "Intro.\n\nAs [fig:a] shows, x.\nMore.\n\n![Cap A](fig:a)\n\n`[fig:b]` is code, [fig:b] is not.\n\n![Cap B](fig:b)"
        "\n\n![Kept](fig:c) [fig:c]\n\nEnd [fig:a]."
    )
    assert referring_paragraph(text, "b") == "`[fig:b]` is code, [fig:b] is not." and referring_paragraph(text, "d") == ""
    # The block after it keeps its indentation (a list item's continuation).
    assert place_after_references("- See [fig:a].\n\n  More of the item.\n\n- Next.", {"a": "Cap"}) == (
        "- See [fig:a].\n\n![Cap](fig:a)\n\n  More of the item.\n\n- Next."
    )
    # A reference inside another figure's caption is no reference.
    assert place_after_references("![See [fig:a] here](fig:b)\n\nText.", {"a": "Cap"}) == "![See [fig:a] here](fig:b)\n\nText."


def test_no_figures_flag_keeps_the_writer_prompt_clean(tmp_path: Path) -> None:
    work = make_work_dir(tmp_path, with_kb=False)
    (work / "kb" / "src1").mkdir(parents=True)
    fx.make_pdf(work / "kb" / "src1" / "report.pdf")
    fake = FakeLLM()
    run = api_run(work, fake, extra=["--no-figures"], output_format="markdown", audit_book=True)
    assert run.exit_code == 0, run.text
    assert not (run.out_dir / KB_FIGURES).exists()
    assert all("[fig:fig_" not in c.user for c in fake.chat_calls("SectionDraft"))


@requires_pandoc
def test_latex_has_figure_environments(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fx.every_figure_fits(monkeypatch)
    work = make_work_dir(tmp_path, with_kb=False)
    (work / "kb" / "src1").mkdir(parents=True)
    fx.make_pdf(work / "kb" / "src1" / "report.pdf")
    run = api_run(work, FakeLLM(), output_format="latex")
    assert run.exit_code == 0, run.text
    [tex] = list(run.out_dir.glob("*.tex"))
    text = tex.read_text(encoding="utf-8")
    assert "\\begin{figure}" in text and "\\includegraphics" in text and "figures/fig_" in text


def test_removing_a_marker_leaves_code_lists_and_math_alone() -> None:
    body = (
        "Intro [fig:gone] text.\n\n- item\n    - nested  item\n\n```python\ndef f():\n    return 1\n\n![x](fig:gone)\n```\n\n"
        "Math $a : b$ and ([fig:gone], [kb_q_page_1_1]) and [fig:ok][fig:gone]."
    )
    result = check_figures(body, set(), placed_elsewhere={"ok"})
    assert result.body == (
        "Intro text.\n\n- item\n    - nested  item\n\n```python\ndef f():\n    return 1\n\n![x](fig:gone)\n```\n\n"
        "Math $a : b$ and ([kb_q_page_1_1]) and [fig:ok]."
    )


def test_renderer_prints_a_figure_once_and_drops_dangling_references(tmp_path: Path) -> None:
    renderer = FigureRenderer(_run_figures(tmp_path), "en")
    first = f"See [fig:{FIG}].\n\n![One](fig:{FIG})"
    second = f"![Two](fig:{FIG})\n\nAgain (see [fig:fig_gone_1]) as [fig:fig_gone_1] shows."
    renderer.number_sections([("1", 1, first), ("2", 1, second)])
    assert renderer.render(first, "1").count("figures/") == 1
    assert renderer.render(second, "2") == "Again as shows."


def test_manifest_images_outside_their_folder_are_ignored(tmp_path: Path) -> None:
    from engine.figures.mine import MANIFEST, MINER_VERSION, SourceFigures

    record = _run_figures(tmp_path).figures[FIG].record
    bad = record.to_json() | {"asset": "../../etc/passwd.png", "id": "fig_bad"}
    good = record.to_json()
    (tmp_path / MANIFEST).write_text(json.dumps({"miner": MINER_VERSION, "figures": [bad, good]}), encoding="utf-8")
    loaded = SourceFigures.load(tmp_path)
    assert loaded is not None and [f.id for f in loaded.figures] == [FIG]


def test_kb_figures_paths_are_relative_and_confined(tmp_path: Path) -> None:
    out = tmp_path / "out"
    out.mkdir()
    run = _run_figures(tmp_path)
    run.dump(out)
    saved = json.loads((out / KB_FIGURES).read_text(encoding="utf-8"))["figures"][0]
    assert saved["asset_path"] == "../a.png" and not saved["source_path"].startswith("/")
    assert RunFigures.load(out).get(FIG) is not None
    saved["asset_path"] = "../../outside.png"
    (out / KB_FIGURES).write_text(json.dumps({"version": 1, "figures": [saved]}), encoding="utf-8")
    assert RunFigures.load(out).get(FIG) is None


def test_figure_trouble_does_not_stop_the_book(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import engine.pipeline.book as book

    async def broken(*_args: object, **_kwargs: object) -> RunFigures:
        raise OSError("disk full")

    monkeypatch.setattr(book, "collect_figures", broken)
    work = make_work_dir(tmp_path, with_kb=False)
    (work / "kb" / "src1").mkdir(parents=True)
    fx.make_pdf(work / "kb" / "src1" / "report.pdf")
    run = api_run(work, FakeLLM(), output_format="markdown")
    assert run.exit_code == 0, run.text
    assert list((run.out_dir / "sections").glob("*.md"))


def test_credits_resolve_when_a_later_run_skips_figures(figure_run) -> None:
    """A resume with figures off rebuilds kb_sources.json without the image
    sources the credits cite; the assembly still resolves every credit."""
    run, _fake = figure_run
    data = json.loads((run.out_dir / "kb_sources.json").read_text(encoding="utf-8"))
    data["sources"] = {k: v for k, v in data["sources"].items() if not v["source_path"].endswith(".png")}
    (run.out_dir / "kb_sources.json").write_text(json.dumps(data), encoding="utf-8")

    rerun = api_run(run.out_dir.parent, FakeLLM(), extra=["--no-figures"], output_format="markdown", resume=True)
    assert rerun.exit_code == 0, rerun.text
    md = next(p for p in rerun.out_dir.glob("*.md")).read_text(encoding="utf-8")
    assert "Unresolved reference" not in md


def test_prices_are_not_math_so_their_markers_are_checked() -> None:
    result = check_figures("It costs $5 here ![c](fig:evil) and $10 there, while $x^2$ keeps `[fig:z]`.", set())
    assert "fig:evil" not in result.body and result.removed == ["evil"]
    assert "$x^2$" in result.body and "`[fig:z]`" in result.body


def test_release_keeps_what_the_saved_text_places(tmp_path: Path) -> None:
    from engine.figures.select import FigureSelector

    selector = FigureSelector(_run_figures(tmp_path))
    selector.reserved[FIG] = ("1", 0.5)
    selector.release("1", keep={FIG})
    assert selector.placed == {FIG: "1"} and not selector.reserved
    assert selector.placed_elsewhere("2") == {FIG}


async def test_a_figure_goes_to_the_section_it_matches_best(tmp_path: Path) -> None:
    """Sections are drafted concurrently: a figure offered to one is offered to
    another that matches it better, never to one that matches it worse; once a
    draft is saved, what it did not place is free again (issue #187)."""
    from engine.figures.select import FigureSelector
    from engine.retrieval.types import Chunk, RetrievalItem

    chunks = [
        Chunk(source_path="/kb/x.pdf", rel_path="x.pdf", source_id="x_pdf_00000000", loc=f"page {page}", rid=f"r{page}",
              cite_key=f"kb_x_pdf_00000000_page_{page}_1", text="t", heading_path=[], page=page, slide=None, section=0, position=page, doc=0)
        for page in (1, 2, 3)
    ]

    def hit(page: int) -> RetrievalItem:
        return RetrievalItem(rid=f"r{page}", kind="kb", source="x.pdf", loc="", score=1.0, cite_key="", text="", chunk_id=page - 1)

    selector = FigureSelector(_run_figures(tmp_path), chunks)
    # Section 1 retrieved the page next to the figure (0.5), section 2 its own page (1.0), section 3 the next page again.
    assert [o.figure.id for o in await selector.offer("1", [hit(3)], [], accept=None, limit=1)] == [FIG]
    assert [o.figure.id for o in await selector.offer("2", [hit(2)], [], accept=None, limit=1)] == [FIG]
    assert await selector.offer("3", [hit(1)], [], accept=None, limit=1) == []
    selector.release("2", keep=set())  # section 2's draft did not use it
    selector.release("1", keep=set())
    assert [o.figure.id for o in await selector.offer("3", [hit(1)], [], accept=None, limit=1)] == [FIG]
    selector.release("3", keep={FIG})
    assert await selector.offer("2", [hit(2)], [], accept=None, limit=1) == []
    selector.release("3", keep=set())  # a later pass dropped it: free again
    assert [o.figure.id for o in await selector.offer("2", [hit(2)], [], accept=None, limit=1)] == [FIG]


def _figures(tmp_path: Path, n: int) -> RunFigures:
    asset = tmp_path / "a.png"
    asset.write_bytes(fx.logo_png())
    out = {}
    for i in range(n):
        record = FigureRecord(
            id=f"fig_x_pdf_00000000_page_{i + 1}_1", source_id="x_pdf_00000000", rel_path="x.pdf", locator="page", number=i + 1, index=1,
            asset="a.png", width=1200, height=600, sha256="0" * 64, phash="0" * 16, origin="vector", caption=f"figure {i}",
        )
        out[record.id] = RunFigure(record, asset, tmp_path / "x.pdf")
    return RunFigures(out)


class _Briefs:
    """An embedding backend whose query vectors are given per text; counts its requests."""

    def __init__(self, vectors: dict[str, list[float]]) -> None:
        self.model, self.parallel, self.vectors, self.requests = "stub", 1, vectors, 0

    async def embed(self, texts, *, kind):  # noqa: ANN001, ANN201
        import numpy as np

        self.requests += 1
        await asyncio.sleep(0)
        return np.array([self.vectors[t] for t in texts], dtype=np.float32)


def _selector(tmp_path: Path, figures: list[list[float]], briefs: dict[str, list[float]], chunks=()):  # noqa: ANN001, ANN202
    import numpy as np

    from engine.figures.select import FigureSelector
    from engine.retrieval.dense import DenseIndex

    backend = _Briefs(briefs)
    selector = FigureSelector(_figures(tmp_path, len(figures)), chunks)
    selector.dense = DenseIndex(np.array(figures, dtype=np.float32), backend)
    return selector, backend


async def test_select_offers_a_figure_where_it_fits_best(tmp_path: Path) -> None:
    """Section "a" is drafted first, but figure 0 illustrates "b" better: it waits
    for "b". Figure 1 fits nothing well enough (below `DENSE_FLOOR`) and is never
    offered, though retrieval found its very page (issue #264)."""
    from engine.retrieval.types import Chunk, RetrievalItem

    chunks = [Chunk(source_path="/kb/x.pdf", rel_path="x.pdf", source_id="x_pdf_00000000", loc="page 2", rid="r2",
                    cite_key="kb_x_pdf_00000000_page_2_1", text="t", heading_path=[], page=2, slide=None, section=0, position=0, doc=0)]
    on_page_2 = [RetrievalItem(rid="r2", kind="kb", source="x.pdf", loc="", score=1.0, cite_key="", text="", chunk_id=0)]
    selector, backend = _selector(
        tmp_path, [[1.0, 0.0, 0.0], [0.0, 0.0, 1.0]], {"brief a": [0.6, 0.8, 0.0], "brief b": [0.9, 0.0, 0.44], "brief c": [0.0, 1.0, 0.0]}, chunks,
    )
    briefs = {"a": ("brief a", None), "b": ("brief b", None), "c": ("brief c", None)}
    await asyncio.gather(selector.plan(briefs), selector.plan(briefs))
    assert backend.requests == 1  # one request for every brief, shared by concurrent callers
    assert await selector.offer("a", on_page_2, ["brief a"], accept=None, limit=2) == []
    offers = await selector.offer("b", on_page_2, ["brief b"], accept=None, limit=2)
    assert [o.figure.id for o in offers] == ["fig_x_pdf_00000000_page_1_1"]
    assert offers[0].score == 0.95  # similarity 0.9 + 0.1 x co-location 0.5 (its page is next to the retrieved one)
    assert await selector.offer("c", on_page_2, ["brief c"], accept=None, limit=2) == []


async def test_select_within_the_margin_a_second_section_may_have_it(tmp_path: Path) -> None:
    from engine.figures.select import BEST_MARGIN

    near = 0.8 - BEST_MARGIN / 2
    selector, _backend = _selector(tmp_path, [[1.0, 0.0]], {"brief a": [0.8, 0.6], "brief b": [near, (1 - near**2) ** 0.5]})
    await selector.plan({"a": ("brief a", None), "b": ("brief b", None)})
    assert len(await selector.offer("b", [], ["brief b"], accept=None, limit=1)) == 1
    # "a" matches it better: the reservation book hands it over (both drafts may then place it).
    assert len(await selector.offer("a", [], ["brief a"], accept=None, limit=1)) == 1


async def test_select_a_section_outside_the_plan_competes_with_the_planned_ones(tmp_path: Path) -> None:
    selector, _backend = _selector(tmp_path, [[1.0, 0.0]], {"brief a": [0.9, 0.44], "brief z": [0.6, 0.8]})
    await selector.plan({"a": ("brief a", None)})
    assert await selector.offer("z", [], ["brief z"], accept=None, limit=1) == []  # 0.6: "a" fits it better
    assert len(await selector.offer("a", [], ["brief a"], accept=None, limit=1)) == 1


async def test_select_a_section_that_may_not_use_a_source_does_not_compete_for_its_figures(tmp_path: Path) -> None:
    """Review of #267: "b" matches the figure best but its source scope excludes the
    figure's source, so "a" (within the floor) gets it."""
    selector, _backend = _selector(tmp_path, [[1.0, 0.0]], {"brief a": [0.6, 0.8], "brief b": [0.9, 0.44]})
    await selector.plan({"a": ("brief a", None), "b": ("brief b", lambda rel_path: rel_path != "x.pdf")})
    assert len(await selector.offer("a", [], ["brief a"], accept=None, limit=1)) == 1


async def test_select_a_failed_or_cancelled_plan_compares_each_section_on_its_own(tmp_path: Path) -> None:
    for failure in (RuntimeError("embeddings down"), asyncio.CancelledError()):
        selector, backend = _selector(tmp_path, [[1.0, 0.0]], {"brief z": [0.9, 0.44]})
        real = backend.embed

        async def broken(texts, *, kind, failure=failure):  # noqa: ANN001, ANN202
            raise failure

        backend.embed = broken
        await asyncio.gather(selector.plan({"a": ("brief a", None)}), selector.plan({"a": ("brief a", None)}))
        backend.embed = real
        assert len(await selector.offer("z", [], ["brief z"], accept=None, limit=1)) == 1


@pytest.mark.parametrize(("pages", "base", "ceiling"), [(0.7, 1, 1), (1.0, 1, 2), (1.2, 1, 2), (2.3, 2, 3), (5.0, 3, 3)])
def test_figure_limits_by_pages(pages: float, base: int, ceiling: int) -> None:
    from engine.figures.select import figure_ceiling, figures_for_pages

    assert (figures_for_pages(pages), figure_ceiling(pages)) == (base, ceiling)


async def test_select_strong_matches_lift_the_limit_but_never_twice_the_same_picture(tmp_path: Path) -> None:
    """Issue #264, owner's decision: a short section may place more than one
    figure when more than one matches it strongly - never two that show the
    same thing (figures 0 and 1 are the same picture reprinted)."""
    from engine.figures.select import figure_limit

    s = 0.6  # similarity of figures 1-3 to the brief (strong), figure 4: 0.5 (not)
    figures = [[1.0, 0.0, 0.0, 0.0], [0.99, 0.141, 0.0, 0.0], [s, 0.8, 0.0, 0.0], [s, 0.0, 0.8, 0.0], [0.5, 0.0, 0.0, 0.866]]
    selector, _backend = _selector(tmp_path, figures, {"brief": [1.0, 0.0, 0.0, 0.0]})
    offers = await selector.offer("a", [], ["brief"], accept=None, limit=1, ceiling=3)
    ids = [o.figure.id.split("_page_")[1] for o in offers]
    # Figure 0 first; its reprint (page 2) skipped; the two strong ones (a tie); page 5 (0.5) not strong.
    assert ids[0] == "1_1" and sorted(ids[1:]) == ["3_1", "4_1"]
    assert figure_limit(1.0, offers) == 2 and figure_limit(0.7, offers) == 1
    # A figure the book already places blocks its reprint elsewhere too.
    selector.mark_placed(["fig_x_pdf_00000000_page_1_1"], "z")
    assert "fig_x_pdf_00000000_page_2_1" not in [o.figure.id for o in await selector.offer("b", [], ["brief"], accept=None, limit=3)]


async def test_dense_similarities_of_nothing_are_empty() -> None:
    import numpy as np

    from engine.retrieval.dense import DenseIndex

    backend = _Briefs({"q": [1.0, 0.0]})
    assert (await DenseIndex(np.zeros((0, 2), dtype=np.float32), backend).similarities(["q"])).shape == (1, 0)
    assert (await DenseIndex(np.eye(2, dtype=np.float32), backend).similarities([])).shape == (0, 2)
    assert backend.requests == 0
    assert await DenseIndex(np.eye(2, dtype=np.float32), backend).search("q") == [(0, 1.0), (1, 0.0)]


def test_rendered_references_leave_code_alone(tmp_path: Path) -> None:
    renderer = FigureRenderer(_run_figures(tmp_path), "en")
    assert renderer.render("Use `[fig:b]` literally.", "1") == "Use `[fig:b]` literally."


@requires_pandoc
def test_figures_survive_a_citation_style_that_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """When citeproc fails the document is assembled again with numbered
    references - with a fresh figure renderer, so no figure goes missing."""
    from engine.assemble.citeproc import CiteprocError
    import engine.pipeline.assembly as assembly

    def broken(*_args, **_kwargs):
        raise CiteprocError("broken style")

    monkeypatch.setattr(assembly, "render_document", broken)
    fx.every_figure_fits(monkeypatch)
    work = make_work_dir(tmp_path, with_kb=False)
    (work / "kb" / "src1").mkdir(parents=True)
    fx.make_pdf(work / "kb" / "src1" / "report.pdf")
    fx.make_image(work / "kb" / "src1" / "service-blueprint.png")
    run = api_run(work, FakeLLM(), output_format="markdown")
    assert run.exit_code == 0, run.text
    sections = {p.stem: p.read_text(encoding="utf-8") for p in (run.out_dir / "sections").glob("*.md")}
    placed = [f for text in sections.values() for f in placed_ids(text)]
    [md_path] = [p for p in run.out_dir.glob("*.md") if p.name != "README.md"]
    md = md_path.read_text(encoding="utf-8")
    assert placed and md.count("*Figure ") == len(placed) and "](fig:" not in md
    assert any("could not be applied" in line for line in run.lines)
    assert not any("which no source has" in line for line in run.lines)


# Lives with the web editor (its tests cannot read outside app/).
SHARED_FIXTURE = Path(__file__).parents[2] / "app" / "src" / "features" / "editor" / "__fixtures__" / "figure-rendering.json"


@pytest.mark.parametrize("language", ["cs", "en"])
def test_rendering_matches_the_shared_fixture(tmp_path: Path, language: str) -> None:
    """The web editor's preview reads the same fixture (`app/src/features/editor/lib/
    figure-rendering.test.ts`), so it prints numbers, captions and references as the book does."""
    data = json.loads(SHARED_FIXTURE.read_text(encoding="utf-8"))
    asset = tmp_path / "a.png"
    asset.write_bytes(fx.logo_png())
    run = RunFigures({
        key: RunFigure(
            FigureRecord(
                id=key, source_id="src", rel_path="x.pdf", locator="page", number=1, index=1, asset="a.png",
                width=800, height=600, sha256="0" * 64, phash="0" * 16, origin="vector",
                label=figure["label"], caption=figure["caption"],
                kind="table" if figure.get("table") else "", table=figure.get("table", []),
            ),
            asset, tmp_path / "x.pdf", credit=False,
        )
        for key, figure in data["figures"].items()
    })
    sections = [
        (f"{chapter}.{index}", chapter, body)
        for chapter, entry in enumerate(data["chapters"], start=1)
        for index, body in enumerate(entry["sections"], start=1)
    ]
    renderer = FigureRenderer(run, language)
    renderer.number_sections(sections)
    assert renderer.numbers == data["expected"]["numbers"]
    expected = data["expected"]["languages"][language]
    from engine.assemble.citeproc import close_adjoined

    # A reference in its own parentheses is handed to the citation step (#337); with no citation next to it, it prints in them.
    rendered = [close_adjoined(renderer.render(body, key)) for key, _chapter, body in sections]
    whole = "\n\n".join(rendered)
    for caption in expected["captions"]:
        assert f"*{caption}*" in whole
    printed_reference = re.compile(r"\(?(?:Obr|obr|Fig|Tab|tab)\.\u00a0[\d.]+\)?")
    for text, references in zip(rendered, expected["references"]):
        at = 0
        for reference in references:
            found = text.find(reference, at)
            assert found >= 0, (reference, text)
            at = found + len(reference)
        assert len(printed_reference.findall(text)) == len(references), text  # nothing else printed: no repeats, no lone ones
    for source, printed in data["tidy"]:
        assert tidy_references(drop_lone_references(source)) == printed


async def test_the_caption_repair_places_no_more_than_the_section_may(tmp_path: Path) -> None:
    """The repair (#271) stays within the section's figure limit: the first referred-to first."""
    from types import SimpleNamespace

    from engine.agents.models import FigureCaption, FigureCaptions
    from engine.events import MemorySink
    from engine.pipeline.book import BookRun

    run = _figures(tmp_path, 3)
    ids = list(run.figures)

    class Captions:
        async def run(self, _llm, values, node_key=None):  # noqa: ANN001, ANN201
            return FigureCaptions(captions=[FigureCaption(id=i, caption=f"Caption {n}") for n, i in enumerate(ids) if i in values["figures"]])

    from engine.figures.select import FigureSelector

    stub = SimpleNamespace(
        selector=FigureSelector(run), figure_limits={"1": 2}, agents={"figure_captions": Captions()}, ctx=SimpleNamespace(llm=None),
        sink=MemorySink(), graph=None, language_label=lambda: "English",
    )
    # A marker the check will drop (never offered) takes no room.
    body = f"See [fig:{ids[2]}] and [fig:{ids[0]}].\n\nAlso [fig:{ids[1]}].\n\n![Stray](fig:fig_never_offered_1)"
    out = await BookRun._place_referenced_figures(stub, "1", body, ids)  # type: ignore[arg-type]
    assert sorted(f for f in placed_ids(out) if f in ids) == sorted([ids[2], ids[0]])  # two at most, the first referred to


async def test_select_a_twin_offered_to_another_section_is_not_offered_again(tmp_path: Path) -> None:
    """Review of #280: sections are drafted concurrently, so a figure reserved for one blocks its
    reprint for the others before any draft is saved."""
    figures = [[1.0, 0.0], [0.99, 0.141]]
    selector, _backend = _selector(tmp_path, figures, {"a": [1.0, 0.0], "b": [0.99, 0.141]})
    assert [o.figure.id for o in await selector.offer("a", [], ["a"], accept=None, limit=1)] == ["fig_x_pdf_00000000_page_1_1"]
    assert await selector.offer("b", [], ["b"], accept=None, limit=1) == []


async def test_select_without_a_dense_index_offers_no_extras(tmp_path: Path) -> None:
    from engine.figures.select import FigureSelector, figure_limit
    from engine.retrieval.types import Chunk, RetrievalItem

    chunks = [Chunk(source_path="/kb/x.pdf", rel_path="x.pdf", source_id="x_pdf_00000000", loc=f"page {p}", rid=f"r{p}",
                    cite_key=f"kb_x_pdf_00000000_page_{p}_1", text="t", heading_path=[], page=p, slide=None, section=0, position=p, doc=0)
              for p in (1, 2, 3)]
    items = [RetrievalItem(rid=f"r{p}", kind="kb", source="x.pdf", loc="", score=1.0, cite_key="", text="", chunk_id=p - 1) for p in (1, 2, 3)]
    selector = FigureSelector(_figures(tmp_path, 3), chunks)
    offers = await selector.offer("a", items, [], accept=None, limit=1, ceiling=3)
    assert len(offers) == 1 and figure_limit(1.0, offers) == 1


def test_a_draft_keeps_its_first_placements_up_to_the_limit(tmp_path: Path) -> None:
    from types import SimpleNamespace

    from engine.events import MemorySink
    from engine.figures.select import FigureSelector
    from engine.pipeline.book import BookRun

    run = _figures(tmp_path, 3)
    ids = list(run.figures)
    stub = SimpleNamespace(selector=FigureSelector(run), figure_limits={"1": 2}, sink=MemorySink())
    stub._check_figures = lambda key, body, allowed: BookRun._check_figures(stub, key, body, allowed)  # type: ignore[attr-defined]
    body = "\n\n".join(f"Text about it [fig:{i}].\n\n![C](fig:{i})" for i in ids)
    out = BookRun._within_figure_limit(stub, "1", body)  # type: ignore[arg-type]
    assert placed_ids(out) == ids[:2] and f"[fig:{ids[2]}]" not in out
def test_a_paragraph_of_references_alone_is_a_botched_placement() -> None:
    """Measured in a PA194 run (#282): the writer wrote `[fig:x]` alone, as the offer listing
    shows figures. The repair places the figure there; the check drops such a paragraph."""
    from engine.figures.markers import place_after_references

    text = "About it [fig:a] here.\n\n[fig:a]\n\nNext."
    assert place_after_references(text, {"a": "Cap"}) == "About it [fig:a] here.\n\n![Cap](fig:a)\n\nNext."
    assert check_figures("Para [fig:b].\n\n![C](fig:b)\n\n[fig:b].\n\nEnd.", {"b"}).body == "Para ([fig:b]).\n\n![C](fig:b)\n\nEnd."
