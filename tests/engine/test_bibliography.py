"""Bibliographic-record resolver (`engine.bibliography`, issue #175).

No network: every outbound request goes through a recording `httpx.MockTransport`
serving responses recorded from the real services (tests/engine/fixtures/bibliography).
Test documents are small PDFs written here, and DOCX built with python-docx.
"""

from __future__ import annotations

import asyncio
import io
import json
import time
from datetime import date
from pathlib import Path
from typing import Any, Callable

import httpx
import pytest

from engine.bibliography import (
    InvalidIdentifier,
    LookupDisabled,
    Resolver,
    ResolveResult,
    from_bibtex,
    normalize_arxiv,
    normalize_doi,
    normalize_isbn,
    normalize_item,
    record_from_filename,
    webpage_record,
)
from engine.bibliography.bibtex import latex_to_text, parse_bibtex
from engine.bibliography.http import (
    BibHttp,
    UnsafeUrl,
    _HostPacer,
    build_url,
    check_url,
)
from engine.bibliography.identifiers import (
    cut_at_references,
    find_arxiv_ids,
    find_dois,
    find_isbns,
)
from engine.config import BibSettings, bib_settings_from_env
from engine.errors import ConfigError
from engine.retrieval.extract import ExtractOptions, Extractor

FIXTURES = Path(__file__).parent / "fixtures" / "bibliography"
CSL = "application/vnd.citationstyles.csl+json"


# ------------------------------------------------------------- documents
def _pdf_string(text: str) -> str:
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def make_pdf(path: Path, pages: list[list[tuple[float, str]]], *, info: dict[str, str] | None = None, xmp: str | None = None) -> Path:
    """A minimal valid PDF: one Helvetica text line per `(font size, text)`,
    top to bottom, an Info dictionary and an optional uncompressed XMP packet."""
    objects: list[bytes] = []

    def add(body: bytes) -> int:
        objects.append(body)
        return len(objects)

    font = add(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    pages_id = len(objects) + 1 + 2 * len(pages) + (1 if xmp else 0) + 1  # reserved below
    kids: list[int] = []
    for lines in pages:
        y, ops = 780.0, []
        for size, text in lines:
            y -= size * 1.6
            ops.append(f"BT /F1 {size} Tf 72 {y:.1f} Td ({_pdf_string(text)}) Tj ET")
        stream = "\n".join(ops).encode("latin-1")
        content = add(b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream")
        kids.append(add(
            b"<< /Type /Page /Parent %d 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 %d 0 R >> >> /Contents %d 0 R >>"
            % (pages_id, font, content)
        ))
    metadata = None
    if xmp:
        packet = xmp.encode("utf-8")
        metadata = add(b"<< /Type /Metadata /Subtype /XML /Length %d >>\nstream\n" % len(packet) + packet + b"\nendstream")
    info_items = "".join(f"/{k} ({_pdf_string(v)}) " for k, v in (info or {}).items())
    info_id = add(f"<< {info_items}>>".encode("latin-1"))
    assert add(b"<< /Type /Pages /Kids [%s] /Count %d >>" % (b" ".join(b"%d 0 R" % k for k in kids), len(kids))) == pages_id
    catalog = add(b"<< /Type /Catalog /Pages %d 0 R%s >>" % (pages_id, b" /Metadata %d 0 R" % metadata if metadata else b""))
    out = io.BytesIO()
    out.write(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(out.tell())
        out.write(b"%d 0 obj\n" % number + body + b"\nendobj\n")
    xref = out.tell()
    out.write(b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1))
    for offset in offsets:
        out.write(b"%010d 00000 n \n" % offset)
    out.write(b"trailer\n<< /Size %d /Root %d 0 R /Info %d 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, catalog, info_id, xref))
    path.write_bytes(out.getvalue())
    return path


def paper_pdf(tmp_path: Path, name: str, front: list[tuple[float, str]], body_pages: int = 3, *, info=None, xmp=None) -> Path:
    body = [[(10, f"Body text of page {n} about service systems and value co-creation.")] for n in range(2, body_pages + 2)]
    return make_pdf(tmp_path / name, [front] + body, info=info, xmp=xmp)


# ------------------------------------------------------------- transport
class Recorder:
    """`httpx.MockTransport` handler: exact URL -> (status, body, headers).
    Unknown URLs answer 404; every request is recorded."""

    def __init__(self, routes: dict[str, tuple[int, str, dict[str, str]]] | None = None) -> None:
        self.routes = dict(routes or {})
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        status, body, headers = self.routes.get(str(request.url), (404, "", {}))
        return httpx.Response(status, text=body, headers=headers)

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self)

    @property
    def urls(self) -> list[str]:
        return [str(r.url) for r in self.requests]


def fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def redirect(location: str) -> tuple[int, str, dict[str, str]]:
    return (302, "", {"location": location})


def ok(body: str) -> tuple[int, str, dict[str, str]]:
    return (200, body, {})


DOI_BEVERUNGEN = "https://doi.org/10.1007%2Fs12525-017-0270-5"
CR_BEVERUNGEN = "https://api.crossref.org/v1/works/10.1007%2Fs12525-017-0270-5/transform"
SEARCH_SELECT = "select=DOI%2Ctitle%2Csubtitle%2Cshort-title%2Cauthor%2Ceditor%2Cissued%2Ctype%2Ccontainer-title"


def settings(tmp_path: Path, **overrides: Any) -> BibSettings:
    values: dict[str, Any] = {"lookup": True, "contact": None, "cache_dir": tmp_path / "bibcache", "openalex": False}
    values.update(overrides)
    return BibSettings(**values)


def resolver(tmp_path: Path, recorder: Recorder, **kwargs: Any) -> Resolver:
    http = BibHttp(kwargs.pop("bib_settings", None) or settings(tmp_path), transport=recorder.transport(), pace=False)
    return Resolver(http.settings, http=http, **kwargs)


# ---------------------------------------------------------- identifiers
def test_doi_normalisation_strips_prefixes_and_trailing_punctuation() -> None:
    assert normalize_doi("https://doi.org/10.1007/S12525-017-0270-5.") == "10.1007/s12525-017-0270-5"
    assert normalize_doi("doi: 10.1287/serv.2.1_2.1),") == "10.1287/serv.2.1_2.1"
    assert normalize_doi("10.1002/(SICI)1097-4571(199806)49:8<693::AID-ASI4>3.0.CO;2-0") .endswith("3.0.co;2-0")
    assert normalize_doi("10.1007%2Fs11747-007-0058-9") == "10.1007/s11747-007-0058-9"
    for bad in ("10.1/abc", "10.1234/x?y=1", "10.1234/a b", "11.1234/x", "10.1234/x#frag", "10.1234/{x}", ""):
        with pytest.raises(InvalidIdentifier):
            normalize_doi(bad)


def test_find_dois_joins_a_doi_broken_across_lines_and_keeps_order() -> None:
    text = "See https://doi.org/10.1016/j.indmarman.\n2013.05.007 and DOI 10.1007/s11747-007-0058-9."
    assert find_dois(text) == ["10.1016/j.indmarman", "10.1016/j.indmarman.2013.05.007", "10.1007/s11747-007-0058-9"]
    assert find_dois("doi:10.1002/asi-\n23456 and 10.1007/x.\nThe next sentence") == ["10.1002/asi-23456", "10.1002/asi-", "10.1007/x"]


def test_isbn_checksums_and_conversion() -> None:
    assert normalize_isbn("978-1-63742-303-5") == "9781637423035"
    assert normalize_isbn("ISBN 0-262-53673-0") == "9780262536738"  # ISBN-10 -> 13
    assert normalize_isbn("0 8044 2957 X") == "9780804429573"
    for bad in ("978-1-63742-303-4", "0-262-53673-1", "12345", "97816374230355"):
        with pytest.raises(InvalidIdentifier):
            normalize_isbn(bad)


def test_isbn_preference_copyright_page_first_and_references_ignored() -> None:
    pages = [
        (1, "A Book Title\nISBN 978-0-262-53673-8 is cited in the preface"),
        (2, "Copyright (c) 2022 Publisher. All rights reserved.\nISBN-13: 978-1-63742-303-5 (paperback)"),
        (3, "Chapter text\nReferences\nSmith (2001). Old Book. ISBN 978-0-08-044295-2"),
    ]
    hits = find_isbns(pages)
    assert [h.isbn for h in hits] == ["9781637423035", "9780262536738"]
    assert hits[0].copyright_context and hits[0].labelled


def test_arxiv_ids_new_and_old_style() -> None:
    assert normalize_arxiv("arXiv:2210.03629v3") == "2210.03629"
    assert normalize_arxiv("https://arxiv.org/abs/hep-th/9901001v2") == "hep-th/9901001"
    assert normalize_arxiv("math.GT/0309136") == "math.GT/0309136"
    for bad in ("2213.03629", "0612.12345", "1412.123456", "hep-th/9913001", "../etc"):
        with pytest.raises(InvalidIdentifier):
            normalize_arxiv(bad)
    page = "arXiv:2210.03629v3 [cs.CL] 10 Mar 2023\nTitle\nReferences\n[1] arXiv:2005.14165"
    assert find_arxiv_ids(page) == ["2210.03629"]
    assert cut_at_references(page).endswith("Title\n")


# ------------------------------------------------------------------ CSL
def test_normalize_item_keeps_citeproc_fields_and_drops_crossref_noise() -> None:
    raw = json.loads(fixture("doi_10.1007_s12525-017-0270-5.csl.json"))
    assert {"reference", "license", "link"} <= raw.keys()
    item = normalize_item(raw, id="src_1234abcd")
    assert item["id"] == "src_1234abcd" and item["type"] == "article-journal"
    assert not {"reference", "license", "link", "indexed", "score", "member"} & item.keys()
    assert item["issued"] == {"date-parts": [[2019, 3]]}  # print issue, not the online-first date
    assert item["author"][0] == {"family": "Beverungen", "given": "Daniel"}
    assert item["DOI"] == "10.1007/s12525-017-0270-5" and item["URL"] == "https://doi.org/10.1007/s12525-017-0270-5"
    assert item["container-title"] == "Electronic Markets" and item["volume"] == "29"


def test_normalize_item_strips_jats_merges_subtitle_and_drops_affiliation_authors() -> None:
    item = normalize_item({
        "type": "journal-article", "title": ["<jats:italic>Service</jats:italic> science &amp; logic"],
        "subtitle": ["A <jats:sc>review</jats:sc>"],
        "author": [{"name": "University of San Francisco"}, {"family": "Alter", "given": "Steven"}, {"literal": "Wulf, Jochen"}],
        "ISBN": ["978-1-63742-303-5"], "DOI": "not-a-doi",
    }, split_literal_names=True)
    assert item["title"] == "Service science & logic: A review"
    assert item["author"] == [{"family": "Alter", "given": "Steven"}, {"family": "Wulf", "given": "Jochen"}]
    assert item["ISBN"] == "9781637423035" and "DOI" not in item
    assert normalize_item({"type": "posted-content", "title": "x"})["type"] == "article"
    assert normalize_item({"type": "nonsense", "title": "x"})["type"] == "document"


def test_a_literal_name_with_a_comma_stays_one_name_outside_provider_records() -> None:
    """Issue #375: a braced BibTeX organisation, or a CSL-JSON literal, is never re-split."""
    record = from_bibtex(
        "@report{a, author = {{Rada pro výzkum, vývoj a inovace}}, title={T}, year={2012}}"
    ).record
    assert record["author"] == [{"literal": "Rada pro výzkum, vývoj a inovace"}]
    assert normalize_item({"title": "T", "author": [{"literal": "Rada pro výzkum, vývoj a inovace"}]})["author"] == [
        {"literal": "Rada pro výzkum, vývoj a inovace"}
    ]
    assert from_bibtex("@misc{b, author = {{Technologická agentura České republiky}}, title={T}}").record["author"] == [
        {"literal": "Technologická agentura České republiky"}
    ]
    # A provider's "Family, Given" literal (DataCite) is still a person.
    assert normalize_item({"title": "T", "author": [{"literal": "Wulf, Jochen"}]}, split_literal_names=True)["author"] == [
        {"family": "Wulf", "given": "Jochen"}
    ]


def test_a_providers_organisation_with_a_comma_stays_one_name() -> None:
    """Issue #426: the provider's kind of name decides; without one, the shape."""
    def authors(*names: dict) -> list[dict]:
        return normalize_item({"title": "T", "author": list(names)}, split_literal_names=True)["author"]

    # Crossref names an organisation `name`; DataCite says `nameType`.
    assert authors({"name": "Ústav fyziky atmosféry AV ČR, v. v. i."}, {"name": "Masaryk Labs, Brno"}) == [
        {"literal": "Ústav fyziky atmosféry AV ČR, v. v. i."}, {"literal": "Masaryk Labs, Brno"},
    ]
    assert authors({"literal": "Masaryk Labs, Brno", "nameType": "Organizational"}) == [{"literal": "Masaryk Labs, Brno"}]
    assert authors({"literal": "novák, jan", "nameType": "Personal"}) == [{"family": "novák", "given": "jan"}]
    # Untyped: ordinary lowercase words make it an organisation's name.
    assert authors({"literal": "Rada pro výzkum, vývoj a inovace"}, {"literal": "Úřad vlády, odbor analýz"}) == [
        {"literal": "Rada pro výzkum, vývoj a inovace"}, {"literal": "Úřad vlády, odbor analýz"},
    ]
    assert authors({"literal": "van der Aalst, Wil"}, {"literal": "Novák, J."}, {"literal": "王, 小明"}) == [
        {"family": "Aalst", "given": "Wil", "non-dropping-particle": "van der"},
        {"family": "Novák", "given": "J."},
        {"family": "王", "given": "小明"},  # no letter case: the shape cannot tell, so it reads as before
    ]
    from engine.bibliography.csl import reads_like_person

    people = ["van 't Hoff, Jacobus", "zu Guttenberg, Karl", "al-Farabi, Abu", "bin Salman, Mohammed",
              "García y Pérez, Juan", "Smith, John jr.", "Aalst, Wil van der", "d'Alembert, Jean", "O'Neil, Cathy"]
    organisations = ["Universidad de Chile, Facultad de Medicina", "Instituto de Salud, Carlos III",
                     "Česká Republika, Ministerstvo Vnitra", "Univerzita Karlova, Přírodovědecká fakulta",
                     "PROGEO, s. r. o."]
    assert [p for p in people if not reads_like_person(p)] == []
    assert [o for o in organisations if reads_like_person(o)] == []


async def test_a_datacite_records_own_name_types_decide(tmp_path: Path) -> None:
    from engine.bibliography import providers

    landing = "https://data.crosscite.org/10.5281%2Fzenodo.1"
    csl = {"type": "report", "title": "T", "author": [{"literal": "Novák, Jan"}, {"literal": "Akademie Věd, Ústav Sociologie"}]}
    native = {"creators": [{"name": "Novák, Jan", "nameType": "Personal"},
                           {"name": "Akademie Věd, Ústav Sociologie", "nameType": "Organizational"}]}
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        accept = request.headers.get("accept", "")
        seen.append(accept)
        if str(request.url).startswith("https://doi.org/"):
            return httpx.Response(302, headers={"location": landing})
        body = native if accept == providers.DATACITE_ACCEPT else csl
        return httpx.Response(200, text=body if isinstance(body, str) else json.dumps(body))

    async with BibHttp(settings(tmp_path), transport=httpx.MockTransport(handler), pace=False) as http:
        item = await providers.fetch_doi(http, "10.5281/zenodo.1")
    assert normalize_item(item, split_literal_names=True)["author"] == [
        {"family": "Novák", "given": "Jan"}, {"literal": "Akademie Věd, Ústav Sociologie"},
    ]
    assert seen.count(providers.DATACITE_ACCEPT) == 2  # doi.org, then DataCite: one lookup more

    # Not asked for a record without a comma in a literal, nor for another agency's DOI.
    seen.clear()
    csl = {"type": "report", "title": "T", "author": [{"family": "Novák", "given": "Jan"}]}
    async with BibHttp(settings(tmp_path / "b"), transport=httpx.MockTransport(handler), pace=False) as http:
        await providers.fetch_doi(http, "10.5281/zenodo.1")
    assert providers.DATACITE_ACCEPT not in seen
    # A DataCite record that cannot be read leaves the shape to decide.
    csl = {"type": "report", "title": "T", "author": [{"literal": "Rada pro výzkum, vývoj a inovace"}]}
    native = "{not json"
    async with BibHttp(settings(tmp_path / "c"), transport=httpx.MockTransport(handler), pace=False) as http:
        item = await providers.fetch_doi(http, "10.5281/zenodo.1")
    assert normalize_item(item, split_literal_names=True)["author"] == [{"literal": "Rada pro výzkum, vývoj a inovace"}]
    native = {"creators": 3}  # an odd shape loses the kinds, never the record
    async with BibHttp(settings(tmp_path / "d"), transport=httpx.MockTransport(handler), pace=False) as http:
        assert (await providers.fetch_doi(http, "10.5281/zenodo.1"))["title"] == "T"
    # A name with two commas is never split: no need to ask.
    seen.clear()
    csl = {"type": "report", "title": "T", "author": [{"literal": "Ústav, Oddělení, Praha"}]}
    async with BibHttp(settings(tmp_path / "e"), transport=httpx.MockTransport(handler), pace=False) as http:
        await providers.fetch_doi(http, "10.5281/zenodo.1")
    assert providers.DATACITE_ACCEPT not in seen


def test_datacite_contributors_type_editors_too() -> None:
    from engine.bibliography.providers import with_datacite_name_types

    item = {"title": "T", "editor": [{"literal": "Masaryk Labs, Brno"}], "author": [{"literal": "Novák, Jan"}]}
    record = {"creators": [{"name": "Novák, Jan", "nameType": "Personal"}],
              "contributors": [{"name": "Masaryk Labs, Brno", "nameType": "Organizational"}]}
    typed = normalize_item(with_datacite_name_types(item, record), split_literal_names=True)
    assert typed["editor"] == [{"literal": "Masaryk Labs, Brno"}]
    assert typed["author"] == [{"family": "Novák", "given": "Jan"}]


def test_fallback_and_webpage_records() -> None:
    assert record_from_filename("Spohrer2007_StepsTowardScience.pdf", id="s1") == {
        "id": "s1", "type": "document", "title": "Spohrer2007 Steps Toward Science",
    }
    item = webpage_record(id="web_1", title="What is <b>service</b>?", url="https://www.example.org/a?b=1",
                          accessed=date(2026, 12, 18), doi="https://doi.org/10.1234/ABC")
    assert item == {
        "id": "web_1", "type": "webpage", "title": "What is service?", "URL": "https://www.example.org/a?b=1",
        "accessed": {"date-parts": [[2026, 12, 18]]}, "container-title": "example.org", "DOI": "10.1234/abc",
    }


# --------------------------------------------------------------- BibTeX
BIBTEX = r"""
@string{jams = "Journal of the Academy of Marketing Science"}
@Article{vargo2008,
  author  = {Vargo, Stephen L. and Lusch, Robert F. and {IBM Research}},
  title   = {Service-dominant logic: continuing the {E}volution},
  journal = jams,
  year    = 2008, month = jan,
  volume  = {36}, number = {1}, pages = {1--10},
  doi     = {10.1007/s11747-007-0069-6},
  url     = {https://example.org/a\_b~c},
}
@inproceedings{k2, title="Caf\'{e} and Na\"ive M\"uller", author="Jos\'e Garc\'ia", booktitle={Proc. X}, year={2019}}
"""


def test_bibtex_to_csl() -> None:
    first, second = parse_bibtex(BIBTEX)
    assert first["type"] == "article-journal" and first["id"] == "vargo2008"
    assert first["author"] == [{"family": "Vargo", "given": "Stephen L."}, {"family": "Lusch", "given": "Robert F."}, {"literal": "IBM Research"}]
    assert first["container-title"] == "Journal of the Academy of Marketing Science"
    assert first["issued"] == {"date-parts": [[2008, 1]]} and first["issue"] == "1" and first["page"] == "1-10"
    assert first["URL"] == "https://example.org/a_b~c" and first["title"] == "Service-dominant logic: continuing the Evolution"
    assert second["type"] == "paper-conference" and second["title"] == "Café and Naïve Müller"
    assert second["author"] == [{"family": "García", "given": "José"}]
    result = from_bibtex(BIBTEX, id="src_x")
    assert (result.status, result.source, result.record["id"], result.record["DOI"]) == ("manual", "bibtex", "src_x", "10.1007/s11747-007-0069-6")
    with pytest.raises(ValueError):
        from_bibtex("not bibtex")
    assert latex_to_text(r"\v{S}koda --- {\em x}") == "Škoda — x"


# --------------------------------------------------------- HTTP safety
def test_urls_outside_the_allow_list_are_refused() -> None:
    for url in ("http://doi.org/x", "https://evil.example/x", "https://doi.org:8443/x", "https://user@doi.org/x",
                "https://doi.org.evil.example/x", "file:///etc/passwd"):
        with pytest.raises(UnsafeUrl):
            check_url(url)
    # an identifier is one fully quoted path segment: no extra levels, query or fragment
    assert build_url("doi.org", "10.1234/../../x?y#z") == "https://doi.org/10.1234%2F..%2F..%2Fx%3Fy%23z"
    with pytest.raises(UnsafeUrl):
        build_url("doi.org", "..")


async def test_bad_identifiers_never_reach_a_url(tmp_path: Path) -> None:
    recorder = Recorder()
    async with resolver(tmp_path, recorder) as r:
        for call, value in ((r.from_doi, "10.1234/x y"), (r.from_isbn, "978-1-63742-303-4"), (r.from_arxiv, "2213.0001")):
            with pytest.raises(InvalidIdentifier):
                await call(value)
    assert recorder.requests == []


async def test_redirect_to_an_unlisted_host_is_not_followed(tmp_path: Path) -> None:
    recorder = Recorder({DOI_BEVERUNGEN: redirect("https://evil.example/steal")})
    async with resolver(tmp_path, recorder) as r:
        result = await r.from_doi("10.1007/s12525-017-0270-5")
    assert result.status == "missing" and result.record is None
    assert recorder.urls == [DOI_BEVERUNGEN]
    assert "allow-list" in result.lookup_errors[0]


async def test_user_agent_has_contact_only_when_configured(tmp_path: Path) -> None:
    for contact, expected in ((None, ")"), ("lib@example.org", "; mailto:lib@example.org)")):
        recorder = Recorder()
        async with resolver(tmp_path, recorder, bib_settings=settings(tmp_path, contact=contact, cache_dir=None)) as r:
            await r.from_doi("10.1234/abcd")
        agent = recorder.requests[0].headers["user-agent"]
        assert agent.startswith("AutoGenBook/") and "github.com/seslab-muni/AutoGenBook" in agent and agent.endswith(expected)


async def test_transient_errors_are_retried_and_never_cached(tmp_path: Path) -> None:
    calls = {"n": 0}

    def flaky(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(503, headers={"retry-after": "1"})

    sleeps: list[float] = []

    async def no_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    http = BibHttp(settings(tmp_path), transport=httpx.MockTransport(flaky), sleep=no_sleep, pace=False)
    async with Resolver(http.settings, http=http) as r:
        result = await r.from_doi("10.1234/abcd")
    assert calls["n"] == 3 and len(sleeps) == 2 and all(1.0 <= s <= 1.1 for s in sleeps)
    assert result.status == "missing" and "HTTP 503" in result.lookup_errors[0]
    assert not list((tmp_path / "bibcache").rglob("*.json"))


def test_host_pacing_reserves_slots_per_host() -> None:
    _HostPacer._next.clear()
    assert _HostPacer.reserve("export.arxiv.org", 3.0, now=100.0) == 0.0
    assert _HostPacer.reserve("export.arxiv.org", 3.0, now=100.5) == pytest.approx(2.5)
    assert _HostPacer.reserve("api.crossref.org", 1.0, now=100.5) == 0.0


# ---------------------------------------------------------- resolution
async def test_doi_pdf_is_verified_and_cached(tmp_path: Path) -> None:
    pdf = paper_pdf(tmp_path, "smart.pdf", [
        (9, "Electron Markets (2019) 29:7-18 https://doi.org/10.1007/s12525-017-0270-5."),
        (20, "Conceptualizing smart service systems"),
        (11, "Daniel Beverungen, Oliver Mueller, Martin Matzner"),
    ])
    recorder = Recorder({DOI_BEVERUNGEN: redirect(CR_BEVERUNGEN), CR_BEVERUNGEN: ok(fixture("doi_10.1007_s12525-017-0270-5.csl.json"))})
    async with resolver(tmp_path, recorder) as r:
        result = await r.resolve_file(pdf, id="kb_src_1")
        assert (result.status, result.source) == ("verified", "doi")
        assert result.record["id"] == "kb_src_1" and result.record["title"] == "Conceptualizing smart service systems"
        assert result.identifiers == {"doi": ["10.1007/s12525-017-0270-5"]}
        assert [r.headers["accept"] for r in recorder.requests] == [CSL, CSL]
        assert recorder.urls == [DOI_BEVERUNGEN, CR_BEVERUNGEN]
        again = await r.resolve_file(pdf, id="kb_src_2")  # whole-file cache: no request
        assert len(recorder.requests) == 2 and again.record["id"] == "kb_src_2"
        doi_again = await r.from_doi("https://doi.org/10.1007/S12525-017-0270-5")  # HTTP cache
        assert len(recorder.requests) == 2 and doi_again.status == "verified" and r.http.cache_hits == 1


async def test_doi_of_a_cited_work_is_not_the_documents_record(tmp_path: Path) -> None:
    pdf = paper_pdf(tmp_path, "other.pdf", [
        (20, "A Completely Different Paper About Queues"),
        (10, "As shown by Beverungen et al. (doi:10.1007/s12525-017-0270-5), smart services matter."),
    ])
    recorder = Recorder({DOI_BEVERUNGEN: redirect(CR_BEVERUNGEN), CR_BEVERUNGEN: ok(fixture("doi_10.1007_s12525-017-0270-5.csl.json"))})
    async with resolver(tmp_path, recorder) as r:
        result = await r.resolve_file(pdf)
    assert result.status == "missing"
    assert any("names another work" in note for note in result.notes)


async def test_xmp_doi_is_used(tmp_path: Path) -> None:
    xmp = '<x:xmpmeta><rdf:RDF><rdf:Description><prism:doi>10.1007/s12525-017-0270-5</prism:doi></rdf:Description></rdf:RDF></x:xmpmeta>'
    pdf = paper_pdf(tmp_path, "xmp.pdf", [(20, "Conceptualizing smart service systems")], xmp=xmp)
    recorder = Recorder({DOI_BEVERUNGEN: redirect(CR_BEVERUNGEN), CR_BEVERUNGEN: ok(fixture("doi_10.1007_s12525-017-0270-5.csl.json"))})
    async with resolver(tmp_path, recorder) as r:
        result = await r.resolve_file(pdf)
    assert (result.status, result.source, result.identifiers["doi"]) == ("verified", "doi", ["10.1007/s12525-017-0270-5"])


async def test_isbn_book_is_verified_with_author_names(tmp_path: Path) -> None:
    front = [(28, "Service in the AI Era"), (14, "Science, Logic, and Architecture Perspectives"), (12, "Spohrer, Maglio, Vargo, Warg")]
    imprint = [(9, "Copyright (c) Business Expert Press, LLC, 2022."), (9, "All rights reserved."),
               (9, "ISBN-13: 978-1-63742-303-5 (paperback)"), (9, "ISBN-13: 978-1-63742-304-2 (e-book)")]
    pdf = make_pdf(tmp_path / "book.pdf", [front, imprint] + [[(10, f"Chapter text {n}.")] for n in range(60)])
    recorder = Recorder({
        "https://openlibrary.org/isbn/9781637423035.json": redirect("/books/OL38206202M.json"),
        "https://openlibrary.org/books/OL38206202M.json": ok(fixture("openlibrary_isbn_9781637423035.json")),
        "https://openlibrary.org/search.json?isbn=9781637423035&fields=author_name": ok(fixture("openlibrary_search_9781637423035.json")),
    })
    async with resolver(tmp_path, recorder) as r:
        result = await r.resolve_file(pdf)
    assert (result.status, result.source) == ("verified", "isbn")
    record = result.record
    assert record["type"] == "book" and record["title"] == "Service in the AI Era: Science, Logic, and Architecture Perspectives"
    assert record["publisher"] == "Business Expert Press" and record["issued"] == {"date-parts": [[2022]]}
    assert [a["family"] for a in record["author"]] == ["Spohrer", "Maglio", "Vargo", "Warg"]
    assert result.identifiers["isbn"][:2] == ["9781637423035", "9781637423042"]


async def test_arxiv_preprint_and_journal_doi_follow(tmp_path: Path) -> None:
    pdf = paper_pdf(tmp_path, "react.pdf", [
        (9, "arXiv:2210.03629v3 [cs.CL] 10 Mar 2023"),
        (17, "REACT: SYNERGIZING REASONING AND ACTING IN LANGUAGE MODELS"),
        (11, "Shunyu Yao, Jeffrey Zhao"),
    ])
    recorder = Recorder({"https://export.arxiv.org/api/query?id_list=2210.03629&max_results=1": ok(fixture("arxiv_2210.03629.xml"))})
    async with resolver(tmp_path, recorder) as r:
        result = await r.resolve_file(pdf)
        assert (result.status, result.source) == ("verified", "arxiv")
        assert result.record["type"] == "article" and result.record["number"] == "arXiv:2210.03629"
        assert result.record["DOI"] == "10.48550/arxiv.2210.03629" and result.record["author"][0]["family"] == "Yao"
        assert recorder.requests[0].headers["accept"] == "application/atom+xml"
        # an entry with a journal DOI resolves to the published version
        recorder.routes["https://export.arxiv.org/api/query?id_list=2308.11432&max_results=1"] = ok(fixture("arxiv_2308.11432.xml"))
        recorder.routes["https://doi.org/10.1007%2Fs11704-024-40231-1"] = ok(json.dumps({
            "type": "journal-article", "title": "A survey on large language model based autonomous agents",
            "author": [{"family": "Wang", "given": "Lei"}], "DOI": "10.1007/s11704-024-40231-1",
        }))
        survey = await r.from_arxiv("arXiv:2308.11432v7")
    assert (survey.status, survey.source, survey.record["DOI"]) == ("verified", "arxiv", "10.1007/s11704-024-40231-1")


REBUILDING_SEARCH = ("https://api.crossref.org/works?query.bibliographic=Rebuilding%20Evolution%3A%20A%20Service%20Science%20Perspective"
                     f"&rows=5&{SEARCH_SELECT}")


@pytest.mark.parametrize(("venue_line", "status"), [
    # The DOI record agrees on the full title, the first author and the printed year.
    ("Proceedings of the 50th Hawaii International Conference on System Sciences | 2017", "verified"),
    # No year on the first pages: a good match, but only a suggestion (issue #241).
    ("Proceedings of the Hawaii International Conference on System Sciences", "suggested"),
])
async def test_title_only_report_is_found_by_crossref_search(tmp_path: Path, venue_line: str, status: str) -> None:
    pdf = paper_pdf(tmp_path, "evolution.pdf", [
        (9, venue_line),
        (18, "Rebuilding Evolution: A Service Science Perspective"),
        (11, "Jim Spohrer, Mohammad Ali Siddike, Youji Kohda"),
        (10, "URI: http://hdl.handle.net/10125/41354 ISBN: 978-0-9981331-0-2"),
    ])
    recorder = Recorder({
        "https://openlibrary.org/isbn/9780998133102.json": (404, "", {}),
        REBUILDING_SEARCH: ok(fixture("crossref_search_rebuilding_evolution.json")),
        "https://doi.org/10.24251%2Fhicss.2017.201": ok(fixture("doi_10.24251_hicss.2017.201.csl.json")),
    })
    async with resolver(tmp_path, recorder) as r:
        result = await r.resolve_file(pdf)
    assert (result.status, result.source) == (status, "crossref-search")
    assert result.record["DOI"] == "10.24251/hicss.2017.201" and result.record["type"] == "paper-conference"
    assert [a["family"] for a in result.record["author"]] == ["Spohrer", "Siddike", "Kohda"]
    assert REBUILDING_SEARCH in recorder.urls


async def test_search_hits_with_other_authors_or_years_are_rejected(tmp_path: Path) -> None:
    # A real Crossref answer for a short title: five works called "... Digital ... Economics",
    # none by the document's authors -> missing, never a guess.
    pdf = paper_pdf(tmp_path, "report.pdf", [
        (9, "NBER Working Paper 23684, August 2017"),
        (20, "Digital Economics"),
        (11, "Avi Goldfarb, Catherine Tucker"),
    ])
    search = f"https://api.crossref.org/works?query.bibliographic=Digital%20Economics&rows=5&{SEARCH_SELECT}"
    recorder = Recorder({search: ok(fixture("crossref_search_digital_economics.json"))})
    async with resolver(tmp_path, recorder) as r:
        result = await r.resolve_file(pdf)
    assert result.status == "missing" and result.record is None and result.lookup_errors == []
    assert recorder.urls == [search]


async def test_llm_extraction_is_suggested_when_lookups_find_nothing(tmp_path: Path) -> None:
    from fake_llm import FakeLLM

    from engine.config import LLMSettings
    from engine.events import MemorySink
    from engine.llm.client import LLMClient
    from engine.llm.usage import UsageLedger

    fake = FakeLLM(overrides={"BibEntry": lambda call: {
        "entry_type": "report", "title": "Quarterly Facilities Review", "authors": ["Novak, Jana", "Campus Services Office"],
        "year": "2024", "venue": "", "publisher": "Example University", "url": "", "doi": "",
    }})
    llm = LLMClient(LLMSettings(base_url="http://fake.local/v1", api_key="k", model="m", mini_model="mini"),
                    ledger=UsageLedger(None), sink=MemorySink(), concurrency=1, transport=fake.transport())
    docx_path = tmp_path / "facilities.docx"
    from docx import Document

    document = Document()
    document.add_heading("Quarterly Facilities Review", level=1)
    document.add_paragraph("Prepared by Jana Novak, Campus Services Office, 2024.")
    document.save(str(docx_path))
    recorder = Recorder()  # every search answers 404 -> no hits
    async with resolver(tmp_path, recorder, llm=llm) as r:
        result = await r.resolve_file(docx_path, id="kb_doc")
        async with Resolver(BibSettings(lookup=False)) as offline_resolver:
            offline = await offline_resolver.resolve_file(docx_path)
    await llm.aclose()
    assert (result.status, result.source) == ("suggested", "llm")
    assert result.record == {
        "id": "kb_doc", "type": "report", "title": "Quarterly Facilities Review",
        "author": [{"family": "Novak", "given": "Jana"}, {"literal": "Campus Services Office"}],
        "issued": {"date-parts": [[2024]]}, "publisher": "Example University",
    }
    assert [c.schema_name for c in fake.chat_calls()] == ["BibEntry"]
    assert offline.status == "missing"


async def test_a_mini_model_the_endpoint_does_not_offer(tmp_path: Path) -> None:
    """Issue #433: the main model reads the record in its place; when the endpoint
    offers neither, that is no unanswered lookup to retry."""
    from fake_llm import FakeLLM

    from engine.config import LLMSettings
    from engine.events import MemorySink
    from engine.llm.client import LLMClient
    from engine.llm.usage import UsageLedger

    docx_path = tmp_path / "facilities.docx"
    from docx import Document

    document = Document()
    document.add_heading("Quarterly Facilities Review", level=1)
    document.add_paragraph("Prepared by Jana Novak, Campus Services Office, 2024.")
    document.save(str(docx_path))
    entry = {"entry_type": "report", "title": "Quarterly Facilities Review", "authors": ["Novak, Jana"],
             "year": "2024", "venue": "", "publisher": "", "url": "", "doi": ""}
    results = []
    for served in (("m",), ("other",)):
        fake = FakeLLM(served_models=served, overrides={"BibEntry": lambda call: entry})
        llm = LLMClient(LLMSettings(base_url="http://fake.local/v1", api_key="k", model="m", mini_model="retired-mini"),
                        ledger=UsageLedger(None), sink=MemorySink(), concurrency=1, transport=fake.transport())
        cache = tmp_path / served[0]  # a resolver of its own: no cached answer
        cache.mkdir()
        async with resolver(cache, Recorder(), llm=llm) as r:
            results.append(await r.resolve_file(docx_path, id="kb_doc"))
        assert llm.in_place_of("retired-mini") == "m"
        await llm.aclose()
    read, unread = results
    assert (read.status, read.source) == ("suggested", "llm")
    assert (unread.status, unread.lookup_errors) == ("missing", [])
    assert any("does not offer the model" in note for note in unread.notes)


def test_a_confident_hit_names_a_title_printed_on_the_page(tmp_path: Path) -> None:
    """Review of #246: a title query the LLM or the metadata supplied proves
    nothing by itself - the record's own title must be printed up front."""
    from engine.bibliography.document import read_document
    from engine.bibliography.resolve import _search_hit_confident

    record = {"type": "book", "title": "This Is Service Design Doing", "DOI": "10.1/x",
              "author": [{"family": "Stickdorn", "given": "Marc"}], "issued": {"date-parts": [[2018]]}}
    printed = read_document(paper_pdf(tmp_path, "a.pdf", [(18, "This Is Service Design Doing"), (11, "Marc Stickdorn, 2018")]))
    unprinted = read_document(paper_pdf(tmp_path, "b.pdf", [(18, "Online Companion: 54 Methods"), (11, "Marc Stickdorn, 2018")]))
    assert _search_hit_confident("This Is Service Design Doing", record, printed)
    assert not _search_hit_confident("This Is Service Design Doing", record, unprinted)


async def test_an_llm_record_without_authors_is_not_suggested(tmp_path: Path) -> None:
    """Issue #241: "Online Companion. 2018." - a guess that names nobody is
    worse than the file-name fallback, so the source stays `missing`."""
    from fake_llm import FakeLLM

    from engine.config import LLMSettings
    from engine.events import MemorySink
    from engine.llm.client import LLMClient
    from engine.llm.usage import UsageLedger

    fake = FakeLLM(overrides={"BibEntry": lambda call: {
        "entry_type": "book", "title": "Online Companion", "authors": [], "year": "2018",
        "venue": "", "publisher": "", "url": "", "doi": "",
    }})
    llm = LLMClient(LLMSettings(base_url="http://fake.local/v1", api_key="k", model="m", mini_model="mini"),
                    ledger=UsageLedger(None), sink=MemorySink(), concurrency=1, transport=fake.transport())
    pdf = paper_pdf(tmp_path, "companion.pdf", [(18, "Online Companion"), (11, "54 methods, 2018")])
    async with resolver(tmp_path, Recorder(), llm=llm) as r:
        result = await r.resolve_file(pdf)
    await llm.aclose()
    assert (result.status, result.record) == ("missing", None)
    assert "llm: no usable record in the opening text" in result.notes


async def test_kill_switch_makes_no_requests(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert bib_settings_from_env({"AUTOGENBOOK_BIB_LOOKUP": "0"}).lookup is False
    assert bib_settings_from_env({}, lookup=False).lookup is False
    assert bib_settings_from_env({"HOME": "/h"}).cache_dir == Path("/h/.cache/autogenbook/bibliography")
    with pytest.raises(ConfigError):
        bib_settings_from_env({"AUTOGENBOOK_BIB_CONTACT": "x; rm -rf"})
    pdf = paper_pdf(tmp_path, "smart.pdf", [(20, "Conceptualizing smart service systems"), (9, "doi:10.1007/s12525-017-0270-5")])
    recorder = Recorder()
    async with resolver(tmp_path, recorder, bib_settings=settings(tmp_path, lookup=False)) as r:
        result = await r.resolve_file(pdf)
        with pytest.raises(LookupDisabled):
            await r.http.get("https://doi.org/10.1007%2Fx")
        via_identifier = await r.from_doi("10.1007/s12525-017-0270-5")
    assert result.status == "missing" and result.identifiers == {"doi": ["10.1007/s12525-017-0270-5"]}
    assert via_identifier.status == "missing" and recorder.requests == []


def test_cli_resolve_source_offline(tmp_path: Path) -> None:
    from engine.cli import main

    pdf = paper_pdf(tmp_path, "smart.pdf", [(20, "Conceptualizing smart service systems"), (9, "doi:10.1007/s12525-017-0270-5")])
    out = io.StringIO()
    code = main(["resolve-source", str(pdf), "--no-bib-lookup", "--no-llm", "--out", str(tmp_path / "r.json")],
                env={"HOME": str(tmp_path)}, stdout=out)
    printed = json.loads(out.getvalue())
    assert code == 3 and printed["status"] == "missing" and printed["identifiers"]["doi"] == ["10.1007/s12525-017-0270-5"]
    assert json.loads((tmp_path / "r.json").read_text()) == printed
    assert main(["resolve-source", str(tmp_path / "nope.pdf")], env={}, stdout=io.StringIO()) == 2


async def test_a_short_record_title_printed_in_running_text_is_not_a_match(tmp_path: Path) -> None:
    # "Service Science" (an encyclopedia entry by the same author, same year) is printed
    # in a paper titled "Service Science and S-D Logic": the printed-title path must not
    # complete a longer query with a shorter record title.
    pdf = paper_pdf(tmp_path, "forum.pdf", [
        (9, "Otago Forum 2, 2008"),
        (20, "Service Science and S-D Logic"),
        (11, "Jim Spohrer"),
        (10, "Service Science is an emerging discipline."),
    ])
    search = f"https://api.crossref.org/works?query.bibliographic=Service%20Science%20and%20S-D%20Logic&rows=5&{SEARCH_SELECT}"
    hits = {"message": {"items": [{"DOI": "10.4135/9781412994231.n62", "title": ["Service Science"], "type": "reference-entry",
                                   "author": [{"family": "Spohrer", "given": "Jim"}], "issued": {"date-parts": [[2008]]}}]}}
    recorder = Recorder({search: ok(json.dumps(hits))})
    async with resolver(tmp_path, recorder) as r:
        result = await r.resolve_file(pdf)
    assert result.status == "missing" and recorder.urls == [search]


async def test_reprints_are_rejected_and_openalex_finds_the_original(tmp_path: Path) -> None:
    # Crossref's index only has later reprints of this 1973 article (2018, 2013): the year rule
    # rejects them; OpenAlex finds the Policy Sciences original. The OpenAlex key is sent but
    # never written to the cache.
    pdf = paper_pdf(tmp_path, "planning.pdf", [
        (9, "Policy Sciences 4 (1973), 155-169"),
        (18, "Dilemmas in a General Theory of Planning"),
        (11, "Horst W. J. Rittel and Melvin M. Webber"),
    ])
    title_query = "Dilemmas%20in%20a%20General%20Theory%20of%20Planning"
    crossref = f"https://api.crossref.org/works?query.bibliographic={title_query}&rows=5&{SEARCH_SELECT}"
    openalex = (f"https://api.openalex.org/works?search={title_query}&per-page=5"
                "&select=doi%2Ctitle%2Cpublication_year%2Cauthorships%2Ctype%2Cprimary_location%2Cbiblio")
    recorder = Recorder({
        crossref: ok(fixture("crossref_search_dilemmas.json")),
        openalex + "&api_key=secret-key": ok(fixture("openalex_search_dilemmas.json")),
        "https://doi.org/10.1007%2Fbf01405730": ok(fixture("doi_10.1007_bf01405730.csl.json")),
    })
    bib = settings(tmp_path, openalex=True, openalex_api_key="secret-key")
    async with resolver(tmp_path, recorder, bib_settings=bib) as r:
        result = await r.resolve_file(pdf)
    assert (result.status, result.source) == ("verified", "openalex-search")  # title, first author and year agree
    assert result.record["DOI"] == "10.1007/bf01405730" and result.record["issued"]["date-parts"][0][0] == 1973
    assert recorder.urls == [crossref, openalex + "&api_key=secret-key", "https://doi.org/10.1007%2Fbf01405730"]
    cached = "".join(p.read_text() for p in (tmp_path / "bibcache").rglob("*.json"))
    assert "secret-key" not in cached and "api.openalex.org" in cached


@pytest.mark.parametrize("name,content", [("broken.pdf", b"%PDF-1.7 not really"), ("broken.docx", b"PK\x03\x04 nope")])
async def test_an_unreadable_file_raises_unreadable_document(tmp_path: Path, name: str, content: bytes) -> None:
    from engine.bibliography import UnreadableDocument

    path = tmp_path / name
    path.write_bytes(content)
    async with Resolver(BibSettings(lookup=False)) as resolver:
        with pytest.raises(UnreadableDocument):
            await resolver.resolve_file(path, id="x")
# ------------------------------------------------------- review hardening
def _elapsed(fn: Callable[[], object]) -> float:
    started = time.perf_counter()
    fn()
    return time.perf_counter() - started


def test_pathological_inputs_stay_linear() -> None:
    from engine.bibliography.document import _XMP_DOI

    # Megabytes of raw PDF bytes go through the XMP pattern; PDF metadata goes through the
    # references-heading pattern (via find_arxiv_ids). Each case took seconds before.
    for payload in (b"prism:doi" + b" " * 8000, b"prism:doi>" + b" " * 8000, b"prism:doi>" + b"<rdf:x>" * 3000 + b" " * 8000,
                    (b"dc:identifier>" + b" " * 20) * 50000):
        assert _elapsed(lambda: list(_XMP_DOI.finditer(payload))) < 2.0
    assert _elapsed(lambda: find_arxiv_ids("\n \t" * 30000 + "\n" * 30000)) < 2.0
    assert _elapsed(lambda: parse_bibtex("@article{k, title={" + "{" * 2000 + "x" + "}" * 2000 + "}}" + " @misc{" * 3000)) < 2.0
    with pytest.raises(ValueError):
        parse_bibtex("@misc{k, title={x}}" + " " * (65 * 1024))


def test_xmp_pattern_still_finds_publisher_dois() -> None:
    from engine.bibliography.document import _XMP_DOI

    found = [m.group(1) for m in _XMP_DOI.finditer(
        b'<prism:doi>10.1007/s12525-017-0270-5</prism:doi>'
        b'<dc:identifier>\n  <rdf:Bag>\n <rdf:li>doi:10.1016/j.emj.2008.04.003</rdf:li>'
        b" pdfx:doi='10.1145/302979.303030'"
    )]
    assert found == [b"10.1007/s12525-017-0270-5", b"10.1016/j.emj.2008.04.003", b"10.1145/302979.303030"]


def test_names_suffixes_particles_and_organisations() -> None:
    from engine.bibliography.csl import parse_name

    assert parse_name("Press, William H.") == {"family": "Press", "given": "William H."}
    assert parse_name("Smith, Jr., John") == parse_name("Smith, John, Jr.") == parse_name("John Smith Jr.") == {
        "family": "Smith", "given": "John", "suffix": "Jr."}
    assert parse_name("von der Aalst, Wil") == {"non-dropping-particle": "von der", "family": "Aalst", "given": "Wil"}
    assert parse_name("Marshall Van Alstyne") == {"family": "Van Alstyne", "given": "Marshall"}
    assert parse_name("Campus Services Office") == {"literal": "Campus Services Office"}
    assert parse_name("John Press", organisations=False) == {"family": "Press", "given": "John"}


def test_bibtex_names_across_line_breaks_and_math_titles() -> None:
    [item] = parse_bibtex("""@book{k,
      author = {Press, William H. and Teukolsky, Saul A.
                and {Barnes and Noble} and Smith, Jr., John},
      title = {The $\\alpha$-helix in $O(n^{2})$ time},
    }""")
    assert item["author"] == [
        {"family": "Press", "given": "William H."}, {"family": "Teukolsky", "given": "Saul A."},
        {"literal": "Barnes and Noble"}, {"family": "Smith", "given": "John", "suffix": "Jr."},
    ]
    assert item["title"] == "The α-helix in O(n^2) time"


async def test_provider_answers_of_unexpected_shape_are_lookup_failures(tmp_path: Path) -> None:
    pdf = paper_pdf(tmp_path, "odd.pdf", [(9, "2017"), (20, "Rebuilding Evolution: A Service Science Perspective"), (11, "Jim Spohrer")])
    recorder = Recorder({
        REBUILDING_SEARCH: ok('{"message": [1, 2]}'),  # items where an object was promised
        "https://openlibrary.org/isbn/9781637423035.json": ok('{"title": "B", "authors": "x", "works": 5, "publishers": {"a": 1}}'),
        "https://openlibrary.org/search.json?isbn=9781637423035&fields=author_name": ok('{"docs": "nope"}'),
        "https://export.arxiv.org/api/query?id_list=2210.03629&max_results=1": ok("<feed><entry>"),
        "https://doi.org/10.1234%2Fabcd": ok('{"title": "T", "author": "not a list", "issued": "x", "journal-issue": 3}'),
    })
    async with resolver(tmp_path, recorder) as r:
        result = await r.resolve_file(pdf)
        assert result.status == "missing" and any("crossref-search" in e for e in result.lookup_errors)
        book = await r.from_isbn("9781637423035")
        assert book.status == "missing" and "fetch_isbn: unexpected answer" in book.lookup_errors[0]
        broken = await r.from_arxiv("2210.03629")
        assert broken.status == "missing" and "invalid XML" in broken.lookup_errors[0]
        odd = await r.from_doi("10.1234/abcd")
        assert odd.status == "verified" and odd.record["title"] == "T" and "author" not in odd.record and "issued" not in odd.record
    from engine.bibliography import providers

    for answer in ('{"results": [{"title": "x", "authorships": "x", "primary_location": 3}]}', '{"results": {"a": 1}}', "[]"):
        recorder.routes["https://api.openalex.org/works?search=x%20y&per-page=5&select=doi%2Ctitle%2Cpublication_year%2Cauthorships%2Ctype%2Cprimary_location%2Cbiblio"] = ok(answer)
        async with resolver(tmp_path / answer[:5].replace("/", "_"), recorder) as r:
            try:
                await providers.openalex_search(r.http, "x y")
            except Exception as exc:  # noqa: BLE001
                from engine.bibliography import LookupFailed

                assert isinstance(exc, LookupFailed)


async def test_datacite_doi_follows_the_crosscite_redirect(tmp_path: Path) -> None:
    # Recorded chain (2026-12): doi.org -> 302 data.crosscite.org -> 200 CSL. DataCite puts
    # "Family, Given" in one literal string.
    recorder = Recorder({
        "https://doi.org/10.21256%2Fzhaw-33620": redirect("https://data.crosscite.org/10.21256%2Fzhaw-33620"),
        "https://data.crosscite.org/10.21256%2Fzhaw-33620": ok(fixture("doi_10.21256_zhaw-33620.datacite.csl.json")),
    })
    async with resolver(tmp_path, recorder) as r:
        result = await r.from_doi("10.21256/zhaw-33620")
    assert result.status == "verified" and result.record["type"] == "article-journal"
    assert result.record["author"][0] == {"family": "Wulf", "given": "Jochen"}
    # A literal with a comma: DataCite's own record is asked for the kinds of name (issue #426);
    # this recorder answers it with the CSL again, which types nothing, so the shape decides.
    from engine.bibliography.providers import DATACITE_ACCEPT

    assert [rq.headers["accept"] for rq in recorder.requests] == [CSL, CSL, DATACITE_ACCEPT, DATACITE_ACCEPT]


async def test_secret_parameters_never_leave_the_first_request(tmp_path: Path) -> None:
    search = "https://api.openalex.org/works?search=x"
    recorder = Recorder({
        search + "&api_key=s3cret": redirect("https://api.openalex.org/works?search=x&api_key=s3cret&page=2"),
        "https://api.openalex.org/works?search=x&page=2": ok('{"results": []}'),
    })
    async with resolver(tmp_path, recorder) as r:
        response = await r.http.get(search, secret_query={"api_key": "s3cret"})
    assert "s3cret" not in response.url and recorder.urls[1] == "https://api.openalex.org/works?search=x&page=2"
    assert "s3cret" not in "".join(p.read_text() for p in (tmp_path / "bibcache").rglob("*.json"))


async def test_oversized_answers_are_refused_before_reading(tmp_path: Path) -> None:
    def huge(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"content-length": str(50 << 20)}, content=b"{}")

    http = BibHttp(settings(tmp_path), transport=httpx.MockTransport(huge), pace=False)
    async with Resolver(http.settings, http=http) as r:
        result = await r.from_doi("10.1234/abcd")
    assert "exceeds" in result.lookup_errors[0]


async def test_deadlines_bound_a_lookup_and_a_whole_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import engine.bibliography.http as bib_http

    async def stall(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(30)
        return httpx.Response(404)

    monkeypatch.setattr(bib_http, "GET_DEADLINE_S", 0.2)
    http = BibHttp(settings(tmp_path), transport=httpx.MockTransport(stall), pace=False)
    async with Resolver(http.settings, http=http) as r:
        started = time.perf_counter()
        result = await r.from_doi("10.1234/abcd")
        assert time.perf_counter() - started < 2 and "within 0.2 s" in result.lookup_errors[0]
    monkeypatch.setattr(bib_http, "GET_DEADLINE_S", 60.0)
    pdf = paper_pdf(tmp_path, "slow.pdf", [(20, "Conceptualizing smart service systems"), (9, "doi:10.1007/s12525-017-0270-5")])
    http = BibHttp(settings(tmp_path, timeout_s=0.3), transport=httpx.MockTransport(stall), pace=False)
    async with Resolver(http.settings, http=http) as r:
        started = time.perf_counter()
        result = await r.resolve_file(pdf)
    assert time.perf_counter() - started < 2
    assert result.status == "missing" and "deadline of 0.3 s" in result.lookup_errors[-1]
    assert bib_settings_from_env({"AUTOGENBOOK_BIB_TIMEOUT_S": "1"}).timeout_s == 5.0


def test_host_queue_wait_is_bounded() -> None:
    _HostPacer._next.clear()
    assert _HostPacer.reserve("api.crossref.org", 10.0, now=0.0, max_wait=15.0) == 0.0
    assert _HostPacer.reserve("api.crossref.org", 10.0, now=0.0, max_wait=15.0) == 10.0
    assert _HostPacer.reserve("api.crossref.org", 10.0, now=0.0, max_wait=15.0) is None  # 20 s away: fail fast
    assert _HostPacer.reserve("api.crossref.org", 10.0, now=6.0, max_wait=15.0) == 14.0  # the refusal reserved nothing


def test_one_pdfium_lock_for_the_process() -> None:
    from engine.bibliography import document
    from engine.retrieval.extract import PDFIUM_LOCK, ExtractOptions, Extractor

    assert document.PDFIUM_LOCK is PDFIUM_LOCK and Extractor(ExtractOptions()).pdfium_lock is PDFIUM_LOCK


def test_normalised_items_stay_within_the_record_bounds() -> None:
    from engine.bibliography.csl import MAX_ITEM_BYTES, MAX_NAMES, MAX_TEXT_CHARS, OTHERS, item_bytes

    many = normalize_item(
        {"type": "article-journal", "title": "ATLAS", "author": [{"family": f"P{i}", "given": "A."} for i in range(3000)]},
        id="x",
    )
    assert len(many["author"]) == MAX_NAMES and many["author"][-1] == OTHERS and many["author"][0]["family"] == "P0"
    heavy = normalize_item(
        {"type": "book", "title": "T" * 5000, "publisher": "P" * 5000,
         "author": [{"family": "F" * 150, "given": "G" * 150} for _ in range(200)]},
        id="x",
    )
    assert item_bytes(heavy) <= MAX_ITEM_BYTES and len(heavy["title"]) == MAX_TEXT_CHARS
    assert heavy["author"][-1] == OTHERS and len(heavy["author"]) < 200
    assert normalize_item(heavy, id="x") == heavy  # stable: a stored record normalises to itself


def test_openalex_runs_only_with_a_key() -> None:
    from engine.config import bib_settings_from_env

    assert not bib_settings_from_env({"AUTOGENBOOK_BIB_OPENALEX": "1"}).openalex
    assert bib_settings_from_env({"AUTOGENBOOK_OPENALEX_API_KEY": "k"}).openalex
    assert not bib_settings_from_env({"AUTOGENBOOK_OPENALEX_API_KEY": "k", "AUTOGENBOOK_BIB_OPENALEX": "0"}).openalex


# ------------------------------------------------------------ scans (#401)
SCAN_TEXT = (
    "Dilemmas in a General Theory of Planning\nHorst W. J. Rittel and Melvin M. Webber\n"
    "Policy Sciences 4 (1973) 155-169\nDOI 10.1007/BF01405730"
)


def scan_pdf(path: Path, pages: int) -> Path:
    """An image-only PDF (no text layer) of `pages` pages."""
    from PIL import Image, ImageDraw

    images = []
    for n in range(pages):
        img = Image.new("RGB", (400, 560), "white")
        ImageDraw.Draw(img).text((40, 40), f"page {n + 1}", fill="black")
        images.append(img)
    images[0].save(path, save_all=True, append_images=images[1:], resolution=50)
    return path


@pytest.fixture
def tesseract(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """A fake Tesseract: the first page it reads holds `state["text"]`, each later one a line of
    its own (the KB drops lines repeated on many pages); it raises while `state["fail"]`."""
    import pytesseract

    state: dict[str, Any] = {"text": SCAN_TEXT, "fail": False, "calls": 0}

    def image_to_string(image, lang):  # noqa: ANN001, ANN202
        state["calls"] += 1
        state["lang"] = lang
        if state["fail"]:
            raise RuntimeError("tesseract crashed")
        return state["text"] if state["calls"] == 1 else f"Body text read on call {state['calls']}."

    monkeypatch.setattr(pytesseract, "image_to_string", image_to_string)
    monkeypatch.setattr(pytesseract, "get_tesseract_version", lambda: "5.5.0")
    return state


def scans(cache: Path | None, *, lang: str = "eng", note: str | None = None) -> Extractor:
    return Extractor(ExtractOptions(ocr=True, ocr_lang=lang, cache_dir=cache, ocr_note=note))


def test_a_scan_is_ocrd_once_between_the_record_lookup_and_the_kb(tmp_path: Path, tesseract: dict[str, Any]) -> None:
    """The lookup reads the first six and last two pages through the KB extractor's page cache;
    the KB build then OCRs only the pages the lookup did not read."""
    from engine.bibliography.document import read_document

    pdf = scan_pdf(tmp_path / "scan.pdf", 10)
    cache = tmp_path / "cache"
    doc = read_document(pdf, scans=scans(cache, lang="ces+eng"))
    assert tesseract["calls"] == 8 and tesseract["lang"] == "ces+eng"
    assert "10.1007/BF01405730" in doc.front_text(2) and doc.reading is None
    kb = scans(cache, lang="ces+eng")
    blocks = kb.extract(pdf, tmp_path).blocks
    assert tesseract["calls"] == 10 and (kb.ocr_cache_hits, kb.ocr_page_reads) == (8, 2)
    assert "Dilemmas in a General Theory of Planning" in " ".join(b.text for b in blocks)
    read_document(pdf, scans=scans(cache, lang="ces+eng"))
    assert tesseract["calls"] == 10  # read again: all from the cache
    read_document(pdf, scans=scans(cache, lang="eng"))
    assert tesseract["calls"] == 18  # another language is another reading


def test_why_a_scan_gave_no_text(tmp_path: Path, tesseract: dict[str, Any]) -> None:
    from engine.bibliography.document import read_document

    pdf = scan_pdf(tmp_path / "scan.pdf", 3)
    assert read_document(pdf).reading == "scan"  # OCR is off
    assert read_document(pdf, scans=scans(None, note="OCR: no Tesseract model for 'cs'")).reading == "ocr-language"
    tesseract["fail"] = True
    doc = read_document(pdf, scans=scans(tmp_path / "cache"))
    assert doc.reading == "ocr-failed" and any(w.startswith("OCR failed") for w in doc.warnings)
    assert not list((tmp_path / "cache").glob("ocr_*.json"))  # a failed page is not cached
    # A file with a text layer is read as it is, OCR or not - its blank pages too (the back of a
    # title page is not a scan).
    text_pdf = make_pdf(tmp_path / "paper.pdf", [[(18, "Dilemmas in a General Theory of Planning")], [], [(10, "Body.")]])
    doc = read_document(text_pdf, scans=scans(None, note="OCR: no Tesseract model for 'cs'"))
    assert (doc.reading, doc.warnings, tesseract["calls"]) == (None, [], 6)


def test_a_scan_with_a_born_digital_cover_sheet_is_still_a_scan(tmp_path: Path, tesseract: dict[str, Any]) -> None:
    """A library's or an archive's cover sheet has a text layer; the scanned pages after it do not."""
    import pypdfium2 as pdfium

    from engine.bibliography.document import read_document

    cover = make_pdf(tmp_path / "cover.pdf", [[(12, "Downloaded from the university library")]])
    pages = scan_pdf(tmp_path / "pages.pdf", 4)
    joined = pdfium.PdfDocument.new()
    joined.import_pages(pdfium.PdfDocument(str(cover)))
    joined.import_pages(pdfium.PdfDocument(str(pages)))
    joined.save(str(tmp_path / "scan.pdf"))
    doc = read_document(tmp_path / "scan.pdf", scans=scans(None))
    assert tesseract["calls"] == 4 and "Downloaded from the university library" in doc.front_text(1)
    assert "10.1007/BF01405730" in doc.front_text(2)
    assert read_document(tmp_path / "scan.pdf").reading == "scan"


async def test_a_scans_printed_doi_resolves_once_ocr_reads_it(tmp_path: Path, tesseract: dict[str, Any]) -> None:
    pdf = scan_pdf(tmp_path / "scan.pdf", 4)
    recorder = Recorder({"https://doi.org/10.1007%2Fbf01405730": ok(fixture("doi_10.1007_bf01405730.csl.json"))})
    async with resolver(tmp_path, recorder) as r:
        unread = await r.resolve_file(pdf, id="kb_1")
        assert (unread.status, unread.reading, recorder.urls) == ("missing", "scan", [])
        found = await r.resolve_file(pdf, id="kb_1", scans=scans(tmp_path / "cache"))
    # Not the result cached for the unread scan: a scan's result is keyed by how it was read.
    assert (found.status, found.source, found.reading) == ("verified", "doi", None)
    assert found.record["DOI"] == "10.1007/bf01405730"
    calls = tesseract["calls"]
    async with resolver(tmp_path, recorder) as r:  # no page cache: only the result cache answers
        again = await r.resolve_file(pdf, id="kb_1", scans=scans(None))
    assert (again.status, tesseract["calls"]) == ("verified", calls)  # a cached result OCRs nothing


async def test_a_result_after_failed_ocr_is_not_cached(tmp_path: Path, tesseract: dict[str, Any]) -> None:
    pdf = scan_pdf(tmp_path / "scan.pdf", 2)
    recorder = Recorder({"https://doi.org/10.1007%2Fbf01405730": ok(fixture("doi_10.1007_bf01405730.csl.json"))})
    tesseract["fail"] = True
    async with resolver(tmp_path, recorder) as r:
        failed = await r.resolve_file(pdf, scans=scans(None))
        tesseract.update(fail=False, calls=0)
        found = await r.resolve_file(pdf, scans=scans(None))
    assert (failed.status, failed.reading) == ("missing", "ocr-failed")
    assert found.status == "verified"
    assert ResolveResult.from_json(failed.to_json()).reading == "ocr-failed"


MAPREDUCE = json.dumps({
    "type": "article-journal", "title": "MapReduce", "subtitle": ["simplified data processing on large clusters"],
    "DOI": "10.1145/1327452.1327492", "author": [{"family": "Dean", "given": "Jeffrey"}],
    "issued": {"date-parts": [[2008]]},
})
MAPREDUCE_URL = "https://doi.org/10.1145%2F1327452.1327492"


@pytest.mark.parametrize("front,found", [
    # The title with its subtitle, printed over two lines: the record's short main title alone
    # is too short to count as printed.
    ("Communications of the ACM 51 (2008)\nDOI: 10.1145/1327452.1327492\nMapReduce: Simplified Data Processing\n"
     "on Large Clusters\nJeffrey Dean and Sanjay Ghemawat", True),
    # A short title as a line of its own, as on a title page, with its author printed.
    ("DOI: 10.1145/1327452.1327492\nMapReduce\nJeffrey Dean and Sanjay Ghemawat", True),
    # ... but not without a second sign (author or year) that the page is the work's own.
    ("DOI: 10.1145/1327452.1327492\nMapReduce\nAn overview for students", False),
    # Named in running text only: the DOI is another work's.
    ("A Study of Batch Processing\nWe build on MapReduce (DOI: 10.1145/1327452.1327492) and its successors.", False),
])
async def test_a_scans_short_record_title_must_be_printed_as_the_documents_title(
    tmp_path: Path, tesseract: dict[str, Any], front: str, found: bool
) -> None:
    tesseract["text"] = front
    pdf = scan_pdf(tmp_path / "scan.pdf", 2)
    async with resolver(tmp_path, Recorder({MAPREDUCE_URL: ok(MAPREDUCE)})) as r:
        result = await r.resolve_file(pdf, scans=scans(None))
    assert (result.status == "verified") is found, result.notes


async def test_a_scanned_books_printed_isbn_resolves(tmp_path: Path, tesseract: dict[str, Any]) -> None:
    """The case #401 is about: a scanned book's title and copyright pages, read by OCR."""
    tesseract["text"] = "KAREL ČAPEK\nVÁLKA S MLOKY\nMilenium Publishing · Praha 1998\n© Milenium Publishing, 1998\nISBN 80-902384-5-9"
    pdf = scan_pdf(tmp_path / "book.pdf", 45)
    edition = json.dumps({"title": "Valka s mloky", "publishers": ["Milenium Publishing"], "publish_date": "1998"})
    async with resolver(tmp_path, Recorder({"https://openlibrary.org/isbn/9788090238459.json": ok(edition)})) as r:
        result = await r.resolve_file(pdf, scans=scans(None, lang="ces+eng"))
    assert (result.status, result.source, result.record["ISBN"]) == ("verified", "isbn", "9788090238459")
