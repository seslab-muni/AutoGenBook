"""KB key grammar, source-level markers and per-source book numbering (#174)."""

from __future__ import annotations

from functools import partial
from pathlib import Path

import pytest

from engine.assemble.audit import audit_sections
from engine.assemble.citations import (
    CitationIndex,
    Numbering,
    Reference,
    add_unindexed_sources,
    bibliography_lines,
    document_group,
    resolve_numeric,
)
from engine.pipeline.text import invalid_citations, strip_citations
from engine.retrieval.ids import KbKey, make_cite_key, parse_kb_key, source_id_from_path, source_marker

PDF = source_id_from_path(Path("3f0c/report.pdf"))
DECK = source_id_from_path(Path("9a1b/deck.pptx"))
NOTES = source_id_from_path(Path("77aa/notes.md"))


def _chunk(source_id: str, path: str, loc_base: str, j: int, loc: str) -> dict[str, str]:
    return {
        "source_path": f"/w/kb/{path}", "loc": loc, "rid": f"RID:kb:{source_id}:{loc_base.replace(' ', '_')}:{j}",
        "cite_key": make_cite_key(source_id, loc_base, j), "excerpt": f"excerpt {loc}",
    }


def _index() -> CitationIndex:
    return CitationIndex.from_kb_sources({
        "cite_keys": {}, "rids": {},
        "chunks": [
            _chunk(PDF, "3f0c/report.pdf", "page 3", 1, "page 3, chunk 1"),
            _chunk(PDF, "3f0c/report.pdf", "page 7", 1, "page 7, chunk 1"),
            _chunk(PDF, "3f0c/report.pdf", "page 12", 2, "page 12, chunk 2"),
            _chunk(DECK, "9a1b/deck.pptx", "slide 4", 1, "slide 4, chunk 1"),
            _chunk(NOTES, "77aa/notes.md", "chunk", 5, "chunk 5"),
        ],
    })


@pytest.mark.parametrize(
    ("key", "expected"),
    [
        (f"kb_{PDF}_page_3_1", KbKey(PDF, "page", 3, 1)),
        (f"kb_{DECK}_slide_4_1", KbKey(DECK, "slide", 4, 1)),
        (f"kb_{NOTES}_chunk_5", KbKey(NOTES, "chunk", None, 5)),
        (f"kb_{PDF}_page_3", KbKey(PDF, "page", 3, None)),
        (f"kb_{PDF}", KbKey(PDF, None, None, None)),
        (f"kb_{NOTES}_chunk", KbKey(NOTES, "chunk", None, None)),
        # A file name that itself looks like a locator still parses at the hash.
        ("kb_notes_page_3_ab12cd34_page_1_2", KbKey("notes_page_3_ab12cd34", "page", 1, 2)),
    ],
)
def test_parse_kb_key(key: str, expected: KbKey) -> None:
    assert parse_kb_key(key) == expected


@pytest.mark.parametrize("key", ["kb_a_pdf_1_page_2_1", "web_x_ab12cd34", "kb_", f"kb_{PDF}_page_", f"kb_{PDF}_7", f"RID:kb:{PDF}:page_3:1"])
def test_parse_kb_key_rejects(key: str) -> None:
    assert parse_kb_key(key) is None


def test_source_marker_round_trips() -> None:
    assert source_marker(PDF, page=5) == f"[kb_{PDF}_page_5]"
    assert source_marker(DECK, slide=2) == f"[kb_{DECK}_slide_2]"
    assert source_marker(NOTES) == f"[kb_{NOTES}]"
    assert parse_kb_key(source_marker(PDF, page=5)[1:-1]) == KbKey(PDF, "page", 5, None)
    assert parse_kb_key(make_cite_key(PDF, "page 3", 1)) == KbKey(PDF, "page", 3, 1)
    with pytest.raises(ValueError):
        source_marker(PDF, page=1, slide=1)


def test_source_marker_is_a_known_citation(tmp_path: Path) -> None:
    index = _index()
    marker = source_marker(PDF, page=5)[1:-1]
    unknown_source = source_marker(source_id_from_path(Path("elsewhere.pdf")), page=1)[1:-1]
    unknown_chunk = f"kb_{PDF}_page_3_9"  # a chunk key the KB does not have stays unknown
    assert index.known(marker) and index.known(f"kb_{NOTES}")
    assert not index.known(unknown_source) and not index.known(unknown_chunk)
    ref = index.lookup(marker)
    assert ref is not None and ref.file_name == "report.pdf" and ref.loc == "page 5" and ref.source_id == PDF

    body = f"Figure credit [{marker}], invented [{unknown_chunk}], other source [{unknown_source}]."
    assert invalid_citations(body, index) == [unknown_chunk, unknown_source]
    assert strip_citations(body, invalid_citations(body, index), index) == f"Figure credit [{marker}], invented, other source."
    report = audit_sections([("1", f"Credit [{marker}].")], index=index, out_dir=tmp_path, mode="strict")
    assert not report.findings


def test_a_page_the_source_does_not_have_is_cited_without_it(tmp_path: Path) -> None:
    """Close-out item 5: a source marker naming page 40 of a 12-page file (or a page of a file
    without pages) is never dropped - the source is cited without the locator, and the index
    records the marker for the run's warning."""
    index = _index()
    beyond, pageless = f"kb_{PDF}_page_40", f"kb_{NOTES}_page_2"
    assert invalid_citations(f"A [{beyond}], B [{pageless}].", index) == []
    assert index.lookup(beyond).loc == "" and index.lookup(pageless).loc == ""
    assert index.locator_problems(f"A [{beyond}], B [{pageless}], C [kb_{PDF}_page_3_1].") == {
        beyond: "report.pdf page 40 (has 12 pages)", pageless: "notes.md page 2 (has no pages)",
    }
    out = resolve_numeric(f"A [{beyond}]. B [kb_{PDF}_page_3_1].", Numbering(index, document_group(index)), "1-1", language="en")
    assert out == "A [1]. B [1, p. 3]."


def test_book_numbering_is_per_source_with_page_locators(tmp_path: Path) -> None:
    index = _index()
    numbering = Numbering(index, document_group(index))
    resolve = partial(resolve_numeric, language="en")
    text = (
        f"One [kb_{PDF}_page_3_1]. Two pages [kb_{PDF}_page_7_1] [kb_{PDF}_page_12_2]. "
        f"Deck [kb_{DECK}_slide_4_1]; notes [kb_{NOTES}_chunk_5]. "
        f"Mixed [kb_{PDF}_page_3_1] [kb_{NOTES}_chunk_5]. Credit [kb_{PDF}_page_5]. "
        f"Both [kb_{NOTES}_chunk_5; kb_{DECK}_slide_4_1]."
    )
    out = resolve(text, numbering, "1-1")
    assert out == (
        "One [1, p. 3]. Two pages [1, pp. 7, 12]. Deck [2, slide 4]; notes [3]. "
        "Mixed [1, p. 3; 3]. Credit [1, p. 5]. Both [3; 2, slide 4]."
    )
    assert bibliography_lines(numbering, "en") == [
        "[1] *report.pdf*, pp. 3, 5, 7, 12 (local knowledge-base source).",
        "[2] *deck.pptx*, slide 4 (local knowledge-base source).",
        "[3] *notes.md* (local knowledge-base source).",
    ]
    assert bibliography_lines(numbering, "cs")[0] == "[1] *report.pdf*, s. 3, 5, 7, 12 (lokální zdroj znalostní báze)."


def test_consecutive_pages_read_as_a_range() -> None:
    index = CitationIndex.from_kb_sources({"chunks": [
        _chunk(PDF, "3f0c/report.pdf", f"page {n}", 1, f"page {n}, chunk 1") for n in (3, 4, 5, 9)
    ]})
    numbering = Numbering(index, document_group(index))
    text = " ".join(f"[kb_{PDF}_page_{n}_1]" for n in (5, 3, 4, 9))
    assert resolve_numeric(text, numbering, "1", language="en") == "[1, pp. 3–5, 9]"


def test_without_a_language_the_numbering_has_no_locators() -> None:
    """Papers and slides render plain `[n]` with the same grouping."""
    index = _index()
    numbering = Numbering(index, document_group(index))
    assert resolve_numeric(f"A [kb_{PDF}_page_3_1] [kb_{PDF}_page_5].", numbering, "1") == "A [1]."


def test_a_source_marker_keeps_only_a_page_or_slide_the_source_has() -> None:
    """`kb_sources.json:sources` gives the page/slide count; without it (an older
    file) the highest page or slide the chunks reach is the limit. A marker past
    it still cites the source, without the locator."""
    index = _index()
    located = lambda key: (index.lookup(key) or Reference(key=key, kind="kb", loc="?")).loc  # noqa: E731
    assert located(f"kb_{PDF}_page_12") == "page 12" and located(f"kb_{PDF}_page_13") == ""
    assert located(f"kb_{PDF}_page_0") == "" and located(f"kb_{PDF}_slide_1") == ""
    assert located(f"kb_{DECK}_slide_4") == "slide 4" and located(f"kb_{DECK}_page_4") == ""
    assert located(f"kb_{NOTES}_page_1") == "" and index.known(f"kb_{NOTES}")

    scanned = source_id_from_path(Path("5c5c/scan.pdf"))
    index = CitationIndex.from_kb_sources({
        "chunks": [_chunk(PDF, "3f0c/report.pdf", "page 3", 1, "page 3, chunk 1")],
        "sources": {
            PDF: {"source_path": "/w/kb/3f0c/report.pdf", "pages": 40},
            scanned: {"source_path": "/w/kb/5c5c/scan.pdf", "pages": 2},
        },
    })
    located = lambda key: (index.lookup(key) or Reference(key=key, kind="kb", loc="?")).loc  # noqa: E731
    assert located(f"kb_{PDF}_page_40") == "page 40" and located(f"kb_{PDF}_page_41") == ""
    # A file without chunks (a scanned PDF) is still a source the engine knows.
    assert index.known(f"kb_{scanned}") and located(f"kb_{scanned}_page_2") == "page 2"
    assert located(f"kb_{scanned}_page_3") == ""
    assert index.lookup(f"kb_{scanned}").file_name == "scan.pdf"


def test_kb_sources_json_lists_every_file_with_its_page_count(tmp_path: Path) -> None:
    import pypdfium2 as pdfium

    from engine.retrieval.extract import ExtractOptions
    from engine.retrieval.kb import KnowledgeBase

    kb_dir = tmp_path / "kb"
    (kb_dir / "a").mkdir(parents=True)
    (kb_dir / "b").mkdir()
    (kb_dir / "a" / "notes.md").write_text("# Notes\n\nSome text about value co-creation.\n", encoding="utf-8")
    pdf = pdfium.PdfDocument.new()
    for _ in range(3):
        pdf.new_page(200, 200)  # blank pages: no text, so no chunks
    pdf.save(str(kb_dir / "b" / "scan.pdf"))
    pdf.close()
    kb = KnowledgeBase.build(kb_dir, cache_dir=None, extract_options=ExtractOptions(cache_dir=tmp_path / "cache"))
    sources = kb.kb_sources_json()["sources"]
    scan = source_id_from_path(Path("b/scan.pdf"))
    notes = source_id_from_path(Path("a/notes.md"))
    assert sources[scan]["pages"] == 3 and "pages" not in sources[notes]
    assert not any(chunk.source_id == scan for chunk in kb.chunks)
    index = CitationIndex.from_kb_sources(kb.kb_sources_json())
    assert index.known(f"kb_{scan}_page_3") and index.known(f"kb_{notes}")


def test_kb_sources_json_attaches_a_sidecar_record_and_never_indexes_it(tmp_path: Path) -> None:
    from engine.bibliography.sidecar import SIDECAR_NAME, write_sidecar
    from engine.retrieval.extract import ExtractOptions
    from engine.retrieval.kb import KnowledgeBase

    kb_dir = tmp_path / "kb"
    for name in ("a", "b", "shared"):
        (kb_dir / name).mkdir(parents=True)
    (kb_dir / "a" / "notes.md").write_text("# Notes\n\nValue co-creation in service systems.\n", encoding="utf-8")
    (kb_dir / "b" / "other.md").write_text("# Other\n\nService-dominant logic.\n", encoding="utf-8")
    (kb_dir / "shared" / "one.txt").write_text("First file.\n", encoding="utf-8")
    (kb_dir / "shared" / "two.txt").write_text("Second file.\n", encoding="utf-8")
    record = {"id": "whatever", "type": "article-journal", "title": "Service Science", "DOI": "10.1000/XYZ"}
    write_sidecar(kb_dir / "a", record, "verified", "doi")
    # A directory with two files: a sidecar there cannot say whose record it is.
    write_sidecar(kb_dir / "shared", record, "manual", "user")
    (kb_dir / "b" / SIDECAR_NAME).write_text('{"record": {"type": "book"}}', encoding="utf-8")  # no title

    kb = KnowledgeBase.build(kb_dir, cache_dir=None, extract_options=ExtractOptions(cache_dir=tmp_path / "cache"))
    assert kb.files == 4 and not any(SIDECAR_NAME in chunk.source_path for chunk in kb.chunks)
    sources = kb.kb_sources_json()["sources"]
    notes = source_id_from_path(Path("a/notes.md"))
    assert sources[notes]["bib_status"] == "verified"
    assert sources[notes]["csl"] == {
        "id": notes, "type": "article-journal", "title": "Service Science", "DOI": "10.1000/xyz",
        "URL": "https://doi.org/10.1000/xyz",
    }
    assert "csl" not in sources[source_id_from_path(Path("b/other.md"))]
    assert all("csl" not in sources[source_id_from_path(Path(f"shared/{n}"))] for n in ("one.txt", "two.txt"))
    assert len(sources) == 4


def test_unindexed_sources_resolve_from_the_key_and_indexed_ones_keep_their_rules() -> None:
    index = CitationIndex.from_kb_sources({"sources": {PDF: {"source_path": "3f0c/report.pdf", "pages": 4}}})
    text = f"A [kb_{DECK}_slide_3_1] [kb_{DECK}] [kb_{PDF}_page_2_1] [kb_{PDF}_page_9]."
    add_unindexed_sources(index, {DECK: "9a1b/deck.pptx", PDF: "3f0c/report.pdf"}, [text])
    chunk = index.lookup(f"kb_{DECK}_slide_3_1")
    assert chunk is not None and (chunk.source_id, chunk.loc, chunk.file_name) == (DECK, "slide 3", "deck.pptx")
    assert index.lookup(f"kb_{DECK}") is not None
    # The run indexed PDF: a chunk it never had stays unresolved; a page past its end cites the
    # source without the page.
    assert index.lookup(f"kb_{PDF}_page_2_1") is None
    assert index.lookup(f"kb_{PDF}_page_9").loc == ""
