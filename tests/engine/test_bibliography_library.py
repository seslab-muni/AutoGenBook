"""A reference library read from a Zotero, Citavi or similar export, and matched to sources.

Fixtures (`fixtures/bibliography/library/`):

- `zotero-group-lib-300.{bib,json,ris}`: the first 300 top-level items (by date added) of the
  public Zotero group "Dried Fish Matters" (zotero.org/groups/dried_fish_matters), exported by
  Zotero's own translators through its public API on 2026-12-25; abstracts, notes and keywords
  removed, nothing else changed.
- `czech-zotero.{bib,json}`, `citavi.ris`: written by hand in the shape of a Zotero BibTeX and
  CSL-JSON export and a Citavi RIS export (not produced by those programs): Czech names, a
  corporate author with a comma and one without, a missing year, a LaTeX-escaped name, editors
  with a particle, an entry without a title. 10.5555 is a test DOI prefix.
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from engine.bibliography.library import (
    SourceRef,
    UnreadableLibrary,
    detect_format,
    match_library,
    parse_library,
)

FIXTURES = Path(__file__).parent / "fixtures" / "bibliography" / "library"


def _read(name: str):
    return parse_library((FIXTURES / name).read_text(encoding="utf-8"), file_name=name)


@pytest.mark.parametrize("name", ["czech-zotero.bib", "czech-zotero.json", "citavi.ris"])
def test_czech_exports_read_alike(name: str) -> None:
    library = _read(name)
    by_title = {e["title"]: e for e in library.entries}
    assert library.skipped == 1  # the entry without a title
    book = by_title["Služby a jejich hodnota: úvod do vědy o službách"]
    assert book["author"] == [{"family": "Novák", "given": "Jan"}, {"family": "Dvořáková", "given": "Šárka"}]
    assert book["ISBN"] == "9788021090002" and book["issued"] == {"date-parts": [[2019]]}
    article = by_title["Spoluvytváření hodnoty ve veřejných službách"]
    assert article["DOI"] == "10.5555/er.2021.0012" and article["page"] == "45-67"
    assert article["author"][1] == {"family": "Řezníček", "given": "Ondřej"}
    # Corporate authors stay one name, with a comma or without (issue #375).
    assert by_title["Metodika hodnocení výzkumných organizací"]["author"] == [
        {"literal": "Rada pro výzkum, vývoj a inovace"}
    ]
    web = by_title["Strategie podpory aplikovaného výzkumu"]
    assert web["author"] == [{"literal": "Technologická agentura České republiky"}]
    assert "issued" not in web  # no year: kept as it is, not guessed
    chapter = by_title["Ekosystémy služeb"]
    assert chapter["container-title"] == "Kapitoly z vědy o službách"
    assert chapter["editor"][0] == {"family": "Šťastná", "given": "Kateřina"}
    assert chapter["editor"][1].get("family") == "Berg" or chapter["editor"][1].get("family") == "van der Berg"


def test_a_latex_escaped_name_reads_as_unicode() -> None:
    library = _read("czech-zotero.bib")
    capek = next(e for e in library.entries if e["title"].startswith("R.U.R."))
    assert capek["author"] == [{"family": "Čapek", "given": "Karel"}]


@pytest.mark.parametrize("name", ["zotero-group-lib-300.bib", "zotero-group-lib-300.json", "zotero-group-lib-300.ris"])
def test_three_hundred_real_entries(name: str) -> None:
    started = time.monotonic()
    library = _read(name)
    assert time.monotonic() - started < 5
    assert (len(library.entries), library.skipped) == (300, 0)
    assert sum(1 for e in library.entries if "DOI" in e) == 115
    assert sum(1 for e in library.entries if "issued" not in e) == 21


def test_the_three_formats_of_one_library_agree() -> None:
    bib, csl, ris = (_read(f"zotero-group-lib-300.{ext}").entries for ext in ("bib", "json", "ris"))
    assert sum(a["title"] == b["title"] for a, b in zip(csl, ris)) == 300
    assert sum(a["title"] == b["title"] for a, b in zip(csl, bib)) >= 298
    assert [e.get("DOI") for e in csl] == [e.get("DOI") for e in ris] == [e.get("DOI") for e in bib]


@pytest.mark.parametrize("ext", ["bib", "ris"])
def test_matching_three_hundred_entries_to_half_of_them(ext: str) -> None:
    """The sources are the CSL-JSON records of the first 150 entries; every one is found, none
    wrongly, and only by a sure basis unless a year is missing on one side."""
    csl = _read("zotero-group-lib-300.json").entries
    entries = _read(f"zotero-group-lib-300.{ext}").entries
    sources = [SourceRef(f"s{i}", record, "x.pdf") for i, record in enumerate(csl[:150])]
    started = time.monotonic()
    matches = match_library(entries, sources)
    assert time.monotonic() - started < 5
    assert [m.source for m in matches[:150]] == [f"s{i}" for i in range(150)]
    assert all(m.source is None for m in matches[150:])
    doubtful = [m for m in matches if m.source and not m.sure]
    assert all(m.basis == "title" and "issued" not in entries[m.entry] for m in doubtful)


def test_matching_rules() -> None:
    entries = _read("czech-zotero.json").entries
    sources = [
        # The same DOI under another title: the identifier wins.
        SourceRef("doi", {"title": "Něco jiného", "DOI": "10.5555/ER.2021.0012"}, "a.pdf"),
        # The same title, another year: alike, but the author confirms.
        SourceRef("year", {"title": "Metodika hodnocení výzkumných organizací", "issued": {"date-parts": [[2018]]}}, "b.pdf"),
        # No record yet: the file name only - never sure.
        SourceRef("file", None, "Kvalita_digitalnich_sluzeb_ve_verejne_sprave.pdf"),
        # The same ISBN.
        SourceRef("isbn", {"title": "Sluzby", "ISBN": "978-80-210-9000-2"}, "c.pdf"),
    ]
    matches = {entries[m.entry]["title"]: (m.source, m.basis, m.sure) for m in match_library(entries, sources) if m.source}
    assert matches == {
        "Spoluvytváření hodnoty ve veřejných službách": ("doi", "doi", True),
        "Metodika hodnocení výzkumných organizací": ("year", "title", False),
        "Kvalita digitálních služeb ve veřejné správě": ("file", "file_name", False),
        "Služby a jejich hodnota: úvod do vědy o službách": ("isbn", "isbn", True),
    }


def test_one_source_is_taken_by_one_entry() -> None:
    entry = {"id": "a", "title": "Ekosystémy služeb", "issued": {"date-parts": [[2020]]}}
    matches = match_library([entry, dict(entry, id="b")], [SourceRef("s", dict(entry), "x.pdf")])
    assert [m.source for m in matches] == ["s", None]


def test_format_detection_and_refusals() -> None:
    assert detect_format("[]", "x.txt") == "csljson"
    assert detect_format("TY  - JOUR\nER  - \n") == "ris"
    assert detect_format("% comment\n@article{a, title={x}}") == "bibtex"
    with pytest.raises(UnreadableLibrary):
        parse_library("hello", file_name="notes.txt")
    with pytest.raises(UnreadableLibrary):
        parse_library("{not json", file_name="x.json")
    with pytest.raises(UnreadableLibrary):
        parse_library("@" * (11 * 1024 * 1024), file_name="x.bib")


# ------------------------------------------------------------- review: what must never happen


def test_a_wrong_record_is_never_a_sure_match() -> None:
    sources = [
        SourceRef("sdl", {"title": "Service-Dominant Logic: Continuing the Evolution", "DOI": "10.1007/s11747-007-0069-6",
                          "issued": {"date-parts": [[2008]]}}, "a.pdf"),
        SourceRef("ss", {"title": "Service Science", "issued": {"date-parts": [[2007]]}}, "b.pdf"),
        SourceRef("intro", {"title": "Introduction"}, "c.pdf"),
        SourceRef("book", {"type": "book", "title": "Handbook of Service Science", "ISBN": "978-80-210-9000-2"}, "d.pdf"),
        SourceRef("twin", {"title": "Value co-creation in public services", "DOI": "10.5555/a",
                           "issued": {"date-parts": [[2021]]}}, "e.pdf"),
    ]
    entries = [
        {"title": "Service-Dominant Logic", "DOI": "10.1016/j.indmarman.2008.01.001", "issued": {"date-parts": [[2008]]}},
        {"title": "Service science: a new academic discipline?", "issued": {"date-parts": [[2007]]}},
        {"title": "Introduction"},
        {"type": "chapter", "title": "Ekosystémy služeb", "ISBN": "978-80-210-9000-2"},
        {"title": "Value co-creation in public services", "DOI": "10.5555/b", "issued": {"date-parts": [[2021]]}},
    ]
    assert [m.sure for m in match_library(entries, sources)] == [False] * 5


def test_a_same_title_without_years_needs_the_same_first_author() -> None:
    source = SourceRef("s", {"title": "Strategie podpory výzkumu", "author": [{"literal": "TA ČR"}]}, "x.pdf")
    same = {"title": "Strategie podpory výzkumu", "author": [{"literal": "TA ČR"}]}
    other = {"title": "Strategie podpory výzkumu", "author": [{"family": "Novák", "given": "Jan"}]}
    assert match_library([same], [source])[0].sure is True
    assert match_library([other], [source])[0].sure is False


def test_a_year_in_a_raw_date_counts() -> None:
    source = SourceRef("s", {"title": "Ekosystémy služeb", "issued": {"date-parts": [[2020]]}}, "x.pdf")
    match = match_library([{"title": "Ekosystémy služeb", "issued": {"raw": "2020"}}], [source])[0]
    assert (match.source, match.sure) == ("s", True)


def test_one_bad_bibtex_entry_does_not_lose_the_rest() -> None:
    text = (
        "@article{a, title = {První}, year = {2020}}\n"
        "@comment{rozpracované (koncept}\n"
        "@article{b, 2bad = {x}, title = {Druhý}}\n"
        "@article{c, title = {Třetí}, year = {2021}}\n"
    )
    library = parse_library(text, file_name="x.bib")
    assert [e["title"] for e in library.entries] == ["První", "Třetí"]
    assert library.unreadable == 1


def test_hostile_input_stays_bounded() -> None:
    # Nested @string macros that would double to gigabytes are refused per field.
    bomb = "@string{a0 = {xxxxxxxxxx}}\n" + "".join(f"@string{{a{i} = a{i - 1} # a{i - 1}}}\n" for i in range(1, 30))
    started = time.monotonic()
    library = parse_library(bomb + "@misc{z, title = a29}\n@misc{ok, title = {Fine}}", file_name="x.bib")
    assert time.monotonic() - started < 2
    assert max(len(e["title"]) for e in library.entries) <= 64 * 1024
    assert library.entries[-1]["title"] == "Fine"
    # A non-flag `circa` is reduced to the flag; nested JSON is refused, not a crash.
    item = parse_library('[{"title": "T", "issued": {"date-parts": [[2020]], "circa": {"x": "' + "y" * 600_000 + '"}}}]',
                         file_name="x.json").entries[0]
    assert item["issued"] == {"date-parts": [[2020]], "circa": True}
    with pytest.raises(UnreadableLibrary):
        parse_library("[" * 100_000 + "]" * 100_000, file_name="x.json")
    # Long RIS continuations read in linear time.
    ris = "TY  - JOUR\nTI  - T\nAB  - a\n" + "pokračování řádku\n" * 200_000 + "ER  - \n"
    started = time.monotonic()
    assert parse_library(ris, file_name="x.ris").entries[0]["title"] == "T"
    assert time.monotonic() - started < 3


def test_matching_the_largest_library_against_record_less_sources_is_bounded() -> None:
    entries = [{"title": f"Studie číslo {i} o službách veřejné správy", "issued": {"date-parts": [[2000 + i % 20]]}}
               for i in range(5000)]
    sources = [SourceRef(f"s{i}", None, f"poznamky_{i}_k_prednasce.pdf") for i in range(200)]
    started = time.monotonic()
    match_library(entries, sources)
    assert time.monotonic() - started < 5  # 1 M pairs: each title is compacted once, not per pair


def test_ris_organisations_with_a_comma() -> None:
    ris = "TY  - RPRT\nAU  - World Health Organization, Regional Office for Europe\nTI  - Report\nER  - \n"
    assert parse_library(ris, file_name="x.ris").entries[0]["author"] == [
        {"literal": "World Health Organization, Regional Office for Europe"}
    ]


def test_unclosed_braces_and_long_concatenations_read_in_linear_time() -> None:
    open_braces = "".join(f"@misc{{k{i}, title={{{{x}}\n" for i in range(3000)) + "@misc{ok, title={Fine}}\n"
    started = time.monotonic()
    library = parse_library(open_braces, file_name="x.bib")
    assert time.monotonic() - started < 2
    assert [e["title"] for e in library.entries] == ["Fine"] and library.unreadable == 3000
    joined = '@misc{a, title = "" ' + '# "" ' * 30_000 + "}\n@misc{b, title={Next}}\n"
    started = time.monotonic()
    assert [e["title"] for e in parse_library(joined, file_name="x.bib").entries] == ["Next"]
    assert time.monotonic() - started < 2


def test_a_surname_that_is_also_an_organisation_word_stays_a_person() -> None:
    ris = "TY  - BOOK\nAU  - Press, William H.\nAU  - Bank, Robert\nTI  - Numerical Recipes\nER  - \n"
    assert parse_library(ris, file_name="x.ris").entries[0]["author"] == [
        {"family": "Press", "given": "William H."}, {"family": "Bank", "given": "Robert"},
    ]


def test_short_names_do_not_defeat_the_prefilter_and_huge_integers_are_refused() -> None:
    entries = [{"title": f"Studie {i} o službách", "issued": {"date-parts": [[2000]]}} for i in range(5000)]
    sources = [SourceRef(f"s{i}", None, f"{i}.pdf") for i in range(200)]
    started = time.monotonic()
    match_library(entries, sources)
    assert time.monotonic() - started < 5  # 1 M pairs: each title is compacted once, not per pair
    with pytest.raises(UnreadableLibrary):
        parse_library('[{"title": "T", "volume": ' + "9" * 5000 + "}]", file_name="x.json")


def test_two_works_with_one_title_are_two_references() -> None:
    from engine.bibliography.library import reference_key

    a = {"title": "Introduction", "author": [{"family": "Novák", "given": "Jan"}]}
    b = {"title": "Introduction", "author": [{"family": "Dvořák", "given": "Jiří"}]}
    assert reference_key(a) != reference_key(b)
