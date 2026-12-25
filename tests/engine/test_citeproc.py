"""Citation styles rendered through pandoc's citeproc (`engine/assemble/citeproc.py`).

The golden file holds what the pinned pandoc release prints for a small
document: a two-source cluster with page locators, a page range, two works of
one author in one year (author-date disambiguation) and a source without a
bibliographic record (the file-name fallback item). The web preview shows the
same strings because the API renders through the same function.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from engine.assemble.citeproc import CiteItem, CiteprocError, csl_locale, render_citations
from engine.assemble.styles import UnknownStyle, available_styles, canonical_style_id, default_style_id, get_style
from helpers import requires_pinned_pandoc

GOLDEN = Path(__file__).resolve().parent / "golden" / "citeproc"
ITEMS = json.loads((GOLDEN / "items.json").read_text(encoding="utf-8"))
CLUSTERS = [
    [CiteItem("src_vargo_1234abcd", "3")],
    [CiteItem("src_spohrer_book_5678abcd", "12"), CiteItem("src_spohrer_report_9abcabcd")],
    [CiteItem("lecture_03_slides_pptx_deadbeef", "5")],
    [CiteItem("src_vargo_1234abcd", "3, 7")],
]
CASES = [("apa", "en"), ("ieee", "en"), ("iso690-numeric-en", "en"), ("iso690-numeric-cs", "cs"), ("iso690-author-date-cs", "cs")]


def _render(style_id: str, language: str) -> dict:
    result = render_citations(CLUSTERS, ITEMS, get_style(style_id), language)
    return {
        "citations": [c.text for c in result.citations],
        "citations_markdown": [c.markdown for c in result.citations],
        "bibliography": [[b.id, b.label, b.text] for b in result.bibliography],
    }


@requires_pinned_pandoc
@pytest.mark.parametrize(("style_id", "language"), CASES)
def test_golden_styles(style_id: str, language: str) -> None:
    expected = json.loads((GOLDEN / "expected.json").read_text(encoding="utf-8"))[f"{style_id}:{language}"]
    assert _render(style_id, language) == expected


@requires_pinned_pandoc
def test_every_shipped_style_renders() -> None:
    for style in available_styles():
        result = render_citations(CLUSTERS, ITEMS, style, "cs")
        assert all(c.text for c in result.citations), style.id
        assert {b.id for b in result.bibliography} == {item["id"] for item in ITEMS}, style.id


@requires_pinned_pandoc
def test_ids_with_any_characters_round_trip() -> None:
    items = [{"id": "web:https://example.org/a b", "type": "webpage", "title": "Page", "URL": "https://example.org/a"}]
    result = render_citations([[CiteItem("web:https://example.org/a b")]], items, get_style("ieee"), "en")
    assert result.citations[0].text == "[1]"
    assert result.bibliography[0].id == "web:https://example.org/a b"


def test_refuses_unknown_items_and_unsafe_locators() -> None:
    with pytest.raises(CiteprocError):
        render_citations([[CiteItem("nope")]], ITEMS, get_style("apa"), "en")
    with pytest.raises(CiteprocError):
        render_citations([[CiteItem("src_vargo_1234abcd", "3]; @x")]], ITEMS, get_style("apa"), "en")


def test_no_clusters_needs_no_pandoc() -> None:
    result = render_citations([], ITEMS, get_style("apa"), "en", pandoc="/nonexistent/pandoc")
    assert result.citations == [] and result.bibliography == []


def test_style_registry() -> None:
    ids = {style.id for style in available_styles()}
    assert {"apa", "harvard-cite-them-right", "ieee", "iso690-numeric-cs", "iso690-author-date-cs", "iso690-numeric-en",
            "iso690-author-date-en", "chicago-author-date", "modern-language-association", "nlm-citation-sequence"} <= ids
    assert get_style("numeric").id == "ieee" and get_style("vancouver").id == "nlm-citation-sequence"
    assert get_style("ieee").numeric and not get_style("apa").numeric
    assert get_style(None, "cs").id == "iso690-numeric-cs" == default_style_id("cs-CZ")
    assert get_style("", "en").id == "iso690-numeric-en"
    assert canonical_style_id(" APA ") == "apa"
    for bad in ("../etc/passwd", "nope", "APA.csl"):
        with pytest.raises(UnknownStyle):
            get_style(bad)
    assert csl_locale("cs") == "cs-CZ" and csl_locale("en-GB") == "en-GB" and csl_locale("xx") == "en-US"


def _item_for(key: str):
    # Stand-in for the assembly's marker -> source lookup: `kb_<id>_page_<n>_<j>`.
    import re

    match = re.match(r"^kb_(?P<sid>.+_[0-9a-f]{8})_page_(?P<page>\d+)_\d+$", key)
    if not match:
        return None
    item = next((i for i in ITEMS if i["id"] == match.group("sid")), None)
    return (CiteItem(item["id"], match.group("page")), item) if item else None


@requires_pinned_pandoc
def test_render_document_merges_pages_and_keeps_document_order() -> None:
    from engine.assemble.citations import CitationIndex
    from engine.assemble.citeproc import render_document

    sections = [
        ("1.1", "Logic [kb_src_vargo_1234abcd_page_3_1] [kb_src_vargo_1234abcd_page_7_2]. Book [kb_src_spohrer_book_5678abcd_page_12_1]."),
        ("1.2", "Again [kb_src_vargo_1234abcd_page_3_1], unknown [kb_nothing_page_1_1]. Code `[kb_src_vargo_1234abcd_page_3_1]`."),
    ]
    doc = render_document(sections, CitationIndex(), _item_for, get_style("ieee"), "en")
    assert doc.sections[0][1] == "Logic [1, pp. 3, 7]. Book [2, p. 12]."
    assert doc.sections[1][1].startswith("Again [1, p. 3], unknown [3].")
    assert doc.sections[1][1].endswith("`[kb_src_vargo_1234abcd_page_3_1]`.")
    assert doc.clusters["kb_src_vargo_1234abcd_page_3_1|kb_src_vargo_1234abcd_page_7_2"].text == "[1, pp. 3, 7]"
    assert doc.unresolved == {"kb_nothing_page_1_1": ["1.2"]}
    assert [b.label for b in doc.bibliography] == ["[1]", "[2]", "[3]"]


HOSTILE = {"id": "hostile_00000000", "type": "report", "title": "Pay ] $5 ~ a ^2 & b | c <b>x</b> *y*",
           "author": [{"family": "Doe", "given": "J."}], "issued": {"date-parts": [[2021]]}}


@requires_pinned_pandoc
def test_hostile_record_text_stays_text_in_markdown_and_footnotes() -> None:
    import subprocess

    from engine.assemble.citations import CitationIndex
    from engine.assemble.citeproc import render_document

    def item_for(key: str):
        return (CiteItem("hostile_00000000", "4"), HOSTILE) if key == "kb_hostile_00000000_page_4_1" else None

    note = render_document([("1", "Claim [kb_hostile_00000000_page_4_1].")], CitationIndex(), item_for,
                           get_style("footnote"), "en")
    body = note.sections[0][1]
    assert body.startswith("Claim^[") and body.endswith("].") and "&#93;" in body
    # Through the same pandoc reader the LaTeX conversion uses: one footnote, the title intact, no math.
    latex = subprocess.run(
        ["pandoc", "-f", "markdown+tex_math_dollars+tex_math_single_backslash+pipe_tables", "-t", "latex"],
        input=body, capture_output=True, text=True, check=True,
    ).stdout
    assert latex.count("\\footnote{") == 1 and "\\textsubscript" not in latex and "\\textsuperscript" not in latex
    assert "\\(" not in latex and "\\[" not in latex and "5" in latex.split("\\footnote{")[1]
    plain = render_document([("1", "x [kb_hostile_00000000_page_4_1]")], CitationIndex(), item_for, get_style("ieee"), "en")
    assert plain.sections[0][1] == "x [1, p. 4]"
    tex = render_document([("1", "x \\cite{kb_hostile_00000000_page_4_1}")], CitationIndex(), item_for,
                          get_style("apa"), "en", raw_tex={"1"})
    assert tex.sections[0][1] == "x (Doe, 2021, p. 4)"


def test_reference_entries_never_start_a_list_or_heading() -> None:
    from engine.assemble.citeproc import BibliographyEntry
    from engine.assemble.markdown import bibliography_entry

    assert bibliography_entry(BibliographyEntry("a", "1.", "Smith.", "Smith.")) == "1\\. Smith."
    assert bibliography_entry(BibliographyEntry("a", "[1]", "Smith.", "Smith.")) == "[1] Smith."
    assert bibliography_entry(BibliographyEntry("a", "", "2. Lecture.", "2. Lecture.")) == "2\\. Lecture."
    assert bibliography_entry(BibliographyEntry("a", "", "# Notes", "# Notes")) == "\\# Notes"


def test_source_items_ignore_a_broken_record() -> None:
    from datetime import date

    from engine.assemble.citations import CitationIndex, Reference
    from engine.assemble.records import SourceItems

    index = CitationIndex()
    index.add(Reference(key="kb_rep_pdf_0000aaaa_page_2_1", source_path="/kb/rep.pdf", loc="page 2, chunk 1"))
    items = SourceItems(index, {"rep_pdf_0000aaaa": {"csl": {"type": "book", "title": ["not", "text"], "author": "John Smith"}}},
                        date(2026, 1, 1))
    cite, item = items("kb_rep_pdf_0000aaaa_page_2_1")
    assert cite.id == "rep_pdf_0000aaaa" and cite.locator == "2"
    assert item["id"] == "rep_pdf_0000aaaa" and isinstance(item.get("title", ""), str)
    assert items("kb_unknown_0000bbbb_page_1_1") is None


def test_list_markers_and_unbalanced_brackets_stay_text() -> None:
    from engine.assemble.citeproc import BibliographyEntry, Rendered, _bracket_safe
    from engine.assemble.markdown import bibliography_entry

    for title, safe in (("(1) Foo", "(1\\) Foo"), ("a) bar", "a\\) bar"), ("iv. Intro", "iv\\. Intro"), ("- y", "\\- y")):
        assert bibliography_entry(BibliographyEntry("x", "", title, title)) == safe
    assert _bracket_safe(Rendered("[1, p. 3]", "[1, p. 3]")).markdown == "[1, p. 3]"
    assert _bracket_safe(Rendered("(report]final.pdf, n.d.)", "")).markdown == "(report&#93;final.pdf, n.d.)"


def _joined(style_id: str, language: str, body: str) -> str:
    """`body` through the figure renderer, the citation step and the assembly's closing pass."""
    import figure_fixtures as fx
    import tempfile

    from engine.assemble.citations import CitationIndex
    from engine.assemble.citeproc import close_adjoined, render_document
    from engine.assemble.figures import FigureRenderer
    from engine.figures.kb import RunFigure, RunFigures
    from engine.figures.types import FigureRecord

    with tempfile.TemporaryDirectory() as tmp:
        asset = Path(tmp) / "t.png"
        asset.write_bytes(fx.logo_png())
        figure = "fig_x_pdf_00000000_page_3_1"
        record = FigureRecord(
            id=figure, source_id="x_pdf_00000000", rel_path="x.pdf", locator="page", number=3, index=1, asset="t.png",
            width=800, height=600, sha256="1" * 64, phash="0" * 16, origin="raster", caption="Views", kind="table",
            table=[["a", "b"], ["1", "2"]], table_check="models",
        )
        renderer = FigureRenderer(RunFigures({figure: RunFigure(record, asset, Path(tmp) / "x.pdf", credit=False)}), language)
        text = body.replace("FIG", figure) + f"\n\n![Views](fig:{figure})"
        renderer.number_sections([("2.1", 2, text)])
        rendered = renderer.render(text, "2.1")
    doc = render_document([("2.1", rendered)], CitationIndex(), _item_for, get_style(style_id), language)
    return close_adjoined(doc.sections[0][1]).split("\n\n")[0].replace("\u00a0", " ")


@requires_pinned_pandoc
@pytest.mark.parametrize(("style_id", "language", "bare", "carried"), [
    # Parenthetical styles: one parenthesis, the parts apart by a semicolon (issue #337).
    ("iso690-numeric-cs", "cs", "Trend (1 s. 3; tab. 2.1).", "Trend (1 s. 3; viz tab. 2.1)."),
    ("iso690-numeric-en", "en", "Trend (1, p. 3; Tab. 2.1).", "Trend (1, p. 3; see Tab. 2.1)."),
    ("iso690-author-date-cs", "cs", "Trend (Vargo a Lusch 2008, s. 3; tab. 2.1).", "Trend (Vargo a Lusch 2008, s. 3; viz tab. 2.1)."),
    ("apa", "en", "Trend (Vargo & Lusch, 2008, p. 3; Tab. 2.1).", "Trend (Vargo & Lusch, 2008, p. 3; see Tab. 2.1)."),
    ("chicago-author-date", "en", "Trend (Vargo and Lusch 2008, 3; Tab. 2.1).", "Trend (Vargo and Lusch 2008, 3; see Tab. 2.1)."),
    ("nlm-citation-sequence", "en", "Trend (1; Tab. 2.1).", "Trend (1; see Tab. 2.1)."),
    # Square brackets: two different delimiters, nothing doubled; inside them it would read as a place in the source.
    ("ieee", "en", "Trend [1, p. 3] (Tab. 2.1).", "Trend [1, p. 3] (see Tab. 2.1)."),
    ("iso690-numeric-brackets-cs", "cs", "Trend [1 s. 3] (tab. 2.1).", "Trend [1 s. 3] (viz tab. 2.1)."),
])
def test_a_citation_and_the_reference_after_it_print_as_one_parenthesis(
    style_id: str, language: str, bare: str, carried: str,
) -> None:
    carrier = "viz" if language == "cs" else "see"
    assert _joined(style_id, language, "Trend [kb_src_vargo_1234abcd_page_3_1] [fig:FIG].") == bare
    assert _joined(style_id, language, f"Trend [kb_src_vargo_1234abcd_page_3_1] ({carrier} [fig:FIG]).") == carried


@requires_pinned_pandoc
def test_a_reference_away_from_a_citation_and_a_note_style_keep_their_own_parentheses() -> None:
    assert _joined("apa", "en", "As [fig:FIG] shows, trends differ [kb_src_vargo_1234abcd_page_3_1].") == \
        "As Tab. 2.1 shows, trends differ (Vargo & Lusch, 2008, p. 3)."
    assert _joined("apa", "en", "Trends differ ([fig:FIG]), as noted [kb_src_vargo_1234abcd_page_3_1].") == \
        "Trends differ (Tab. 2.1), as noted (Vargo & Lusch, 2008, p. 3)."
    note = _joined("footnote", "en", "Trend [kb_src_vargo_1234abcd_page_3_1] [fig:FIG].")
    assert note.startswith("Trend^[") and note.endswith("] (Tab. 2.1).")


@requires_pinned_pandoc
def test_a_reference_in_its_own_parentheses_keeps_its_case_and_its_parentheses_at_the_edges() -> None:
    """Review of #337: the marks are no whitespace - a body ending or starting with the reference
    keeps both parentheses, and a reference after a sentence's end is not capitalised."""
    assert _joined("iso690-numeric-cs", "cs", "Trend ukazuje ([fig:FIG])") == "Trend ukazuje (tab. 2.1)"
    assert _joined("iso690-numeric-cs", "cs", "([fig:FIG]) ukazuje trend.") == "(tab. 2.1) ukazuje trend."
    assert _joined("iso690-numeric-cs", "cs", "Konec. ([fig:FIG]) Další.") == "Konec. (tab. 2.1) Další."
    for body in ("Trend [kb_src_vargo_1234abcd_page_3_1] ([fig:FIG])", "([fig:FIG]) x [kb_src_vargo_1234abcd_page_3_1]."):
        assert not re.search("[]", _joined("apa", "en", body))
