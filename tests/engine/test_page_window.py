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
    # The sentence the break cuts ("... as principal investigator.") counts for both pages.
    crossing = "Work began under the code name Project PX, with Brainerd as principal investigator."
    assert page_text(chunk, 1) == f"{P1} investigator." and "June 1944" not in page_text(chunk, 1)
    assert page_text(chunk, 2) == f"{crossing} Assembly of the computer began in June 1944."
    assert "designed the machine" not in page_text(chunk, 2)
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
    second = "so it continues. " + " ".join(f"Line {n} of the second page." for n in range(30))
    [block] = _join_cross_page_paragraphs([Block("paragraph", first, page=1), Block("paragraph", second, page=2)])
    doc = ExtractedDoc(path=str(tmp_path / "s" / "eniac.pdf"), rel_path="s/eniac.pdf", blocks=[block])
    chunks = chunk_document(doc, 0, tmp_path, budget=60)
    assert len(chunks) > 2 and all(c.page == 1 for c in chunks)  # keys as before: the page it starts on
    on_one = " ".join(page_text(c, 1) for c in chunks)
    on_two = " ".join(page_text(c, 2) for c in chunks)
    # The crossing sentence ("... goes on and so it continues.") counts for both.
    assert "Line 1 of the second page" not in on_one and "first page" in on_one and "so it continues" in on_one
    assert "Line 1 of the second page" in on_two and "first page" not in on_two



def test_whitespace_in_a_split_paragraph_does_not_move_the_break(tmp_path: Path) -> None:
    """`split_long` collapses whitespace; the break is placed in that same text (a double space or a
    no-break space before it used to push it into the next page's words)."""
    for space in ("  ", "\xa0"):
        first = space.join(f"Sentence {n} of the first page." for n in range(30)) + " The paragraph goes on and"
        second = "so it continues. " + " ".join(f"Line {n} of the second page." for n in range(30))
        [block] = _join_cross_page_paragraphs([Block("paragraph", first, page=1), Block("paragraph", second, page=2)])
        doc = ExtractedDoc(path=str(tmp_path / "s" / "eniac.pdf"), rel_path="s/eniac.pdf", blocks=[block])
        chunks = chunk_document(doc, 0, tmp_path, budget=60)
        on_one = " ".join(page_text(c, 1) for c in chunks)
        on_two = " ".join(page_text(c, 2) for c in chunks)
        assert "Line 1 of the second page" not in on_one and "Sentence 29 of the first page" in on_one, repr(space)
        assert "Line 29 of the second page" in on_two and "first page" not in on_two, repr(space)
        for c in chunks:
            for offset, _page in c.page_breaks:
                assert offset == 0 or c.text[offset:].startswith("so it continues"), (repr(space), c.text[offset - 10:offset + 10])


def test_an_index_pickled_before_page_breaks_reads_as_before() -> None:
    import pickle

    chunk = _chunk(f"{P1} {P2}", 1)
    state = dict(chunk.__dict__)
    state.pop("page_breaks", None)
    old = Chunk.__new__(Chunk)
    old.__dict__.update(state)  # as an old pickle restores it: no `page_breaks` in its state
    restored = pickle.loads(pickle.dumps(old))
    assert page_text(restored, 1) == f"{P1} {P2}" and page_text(restored, 2) == ""


def test_closing_quotes_and_brackets_do_not_move_a_split_paragraph_s_break(tmp_path: Path) -> None:
    for close in ("”", ")"):
        opening = "“" if close == "”" else "("
        first = " ".join(f"Sentence {n} of the {opening}first page.{close}" for n in range(30)) + " The paragraph goes on and"
        second = "so it continues. " + " ".join(f"Line {n} of the second page." for n in range(30))
        [block] = _join_cross_page_paragraphs([Block("paragraph", first, page=1), Block("paragraph", second, page=2)])
        doc = ExtractedDoc(path=str(tmp_path / "s" / "eniac.pdf"), rel_path="s/eniac.pdf", blocks=[block])
        for budget in (40, 60, 100):
            chunks = chunk_document(doc, 0, tmp_path, budget=budget)
            on_two = " ".join(page_text(c, 2) for c in chunks)
            on_one = " ".join(page_text(c, 1) for c in chunks)
            assert "first page" not in on_two and "Line 1 of the second page" not in on_one, (close, budget)
            for c in chunks:
                for offset, _page in c.page_breaks:
                    assert offset == 0 or c.text[offset:].startswith("so it continues"), (close, budget)


def test_a_sentence_the_splitter_does_not_end_reaches_only_so_far_into_the_other_page() -> None:
    """Footnote markers (`[ 1 5 ]`) keep the sentence splitter from ending a sentence: the part of
    a cut sentence a page takes from the other one is bounded, cut at a full stop."""
    page1 = " ".join(f"Fact {n} on page one is stated here (ACE). [ 1 {n} ]" for n in range(12)) + " The design work went on"
    page2 = "into the next year. [ 2 0 ] " + " ".join(f"Point {n} on page two is stated here. [ 3 {n} ]" for n in range(12))
    chunk = _chunk(f"{page1} {page2}", 1, [(len(page1) + 1, 2)])
    one, two = page_text(chunk, 1), page_text(chunk, 2)
    assert "Point 3 on page two" not in one and "Fact 8 on page one" not in two
    assert "into the next year" in one and "The design work went on" in two  # the cut sentence, in both


def test_two_glues_on_the_same_page_do_not_duplicate_it() -> None:
    text = "One on page one and two on page two and more on page two continues here."
    chunk = _chunk(text, 1, [(len("One on page one and "), 2), (len("One on page one and two on page two and "), 2)])
    two = page_text(chunk, 2)
    assert two.count("more on page two") == 1
