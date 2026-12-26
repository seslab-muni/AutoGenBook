"""A page citation is judged against that page's text only (issue #392): a paragraph glued across a
page break keeps the page it starts on, but its continuation is the next page's."""

from __future__ import annotations

from pathlib import Path

from engine.pipeline.support import Excerpts, page_text
from engine.retrieval.chunking import chunk_document
from engine.retrieval.extract import _join_cross_page_paragraphs
from engine.retrieval.types import Block, Chunk, ExtractedDoc

P1 = "Mauchly and Eckert designed the machine for the army. Work began under the code name Project PX, with Brainerd as principal"
P2 = "investigator. Assembly of the computer began in June 1944."


def _chunk(text: str, page: int, breaks=()) -> Chunk:
    return Chunk(source_path="/kb/s/eniac.pdf", rel_path="s/eniac.pdf", source_id="s_eniac_ab12cd34", loc=f"page {page}, chunk 1",
                 rid="r", cite_key=f"kb_s_eniac_ab12cd34_page_{page}_1", text=text, heading_path=[], page=page, slide=None,
                 section=0, position=0, doc=0, page_breaks=tuple(breaks))


def test_a_glued_paragraph_records_where_the_next_page_begins() -> None:
    [block] = _join_cross_page_paragraphs([Block("paragraph", P1, page=1), Block("paragraph", P2, page=2)])
    assert block.page == 1 and block.text == f"{P1} {P2}"
    [(offset, page)] = block.page_breaks
    assert page == 2 and block.text[offset:] == P2
    assert Block.from_json(block.to_json()) == block  # the extraction cache keeps it


def test_a_chunk_carries_the_break_and_keeps_its_page_and_key(tmp_path: Path) -> None:
    [block] = _join_cross_page_paragraphs([Block("paragraph", P1, page=1), Block("paragraph", P2, page=2)])
    doc = ExtractedDoc(path=str(tmp_path / "s" / "eniac.pdf"), rel_path="s/eniac.pdf", blocks=[Block("paragraph", "Intro.", page=1), block])
    [chunk] = chunk_document(doc, 0, tmp_path)
    assert chunk.page == 1 and chunk.cite_key.endswith("_page_1_1")
    [(offset, page)] = chunk.page_breaks
    assert page == 2 and chunk.text[offset:] == P2


def test_page_text_cuts_at_the_break_and_an_old_chunk_counts_whole() -> None:
    text = f"{P1} {P2}"
    chunk = _chunk(text, 1, [(len(P1) + 1, 2)])
    assert page_text(chunk, 1) == P1 and page_text(chunk, 2) == P2
    assert page_text(_chunk(text, 1), 1) == text  # extracted before #392: as before


def test_a_page_key_reads_only_its_own_page() -> None:
    class KB:
        chunks = [_chunk(f"{P1} {P2}", 1, [(len(P1) + 1, 2)]), _chunk("The machine weighed 27 tonnes.", 2)]

    excerpts = Excerpts("", KB(), {})
    page1 = excerpts.get("kb_s_eniac_ab12cd34_page_1", "Assembly of the computer began in June 1944.")
    page2 = excerpts.get("kb_s_eniac_ab12cd34_page_2", "Assembly of the computer began in June 1944.")
    assert "June 1944" not in page1 and "Project PX" in page1
    assert "June 1944" in page2 and "27 tonnes" in page2


def test_an_over_long_glued_paragraph_split_into_pieces_keeps_its_breaks(tmp_path: Path) -> None:
    first = " ".join(f"Sentence {n} of the first page." for n in range(30)) + " The paragraph goes on and"
    second = " ".join(f"line {n} of the second page." for n in range(30))
    [block] = _join_cross_page_paragraphs([Block("paragraph", first, page=1), Block("paragraph", second, page=2)])
    doc = ExtractedDoc(path=str(tmp_path / "s" / "eniac.pdf"), rel_path="s/eniac.pdf", blocks=[block])
    chunks = chunk_document(doc, 0, tmp_path, budget=60)
    assert len(chunks) > 2 and all(c.page == 1 for c in chunks)  # keys as before: the page it starts on
    on_one = " ".join(page_text(c, 1) for c in chunks)
    on_two = " ".join(page_text(c, 2) for c in chunks)
    assert "second page" not in on_one and "first page" in on_one
    assert "second page" in on_two and "Sentence 29" not in on_two.replace("Sentence 29 of the first page.", "")
