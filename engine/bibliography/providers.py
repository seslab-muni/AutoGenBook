"""Bibliographic data providers, each a thin mapping over one free API.

Every function takes an already validated identifier or a search string,
goes out only through `BibHttp` (allow-listed hosts, quoted URLs) and returns
CSL-JSON-shaped dicts (normalised later by `csl.normalize_item`), `None`
for a definite miss, or raises `LookupFailed`.

- `fetch_doi`: doi.org content negotiation (`application/vnd.citationstyles.csl+json`),
  which covers Crossref, DataCite, mEDRA and JaLC DOIs alike; for a DataCite
  record with a comma in a literal name, DataCite's own JSON says whether the
  name is a person's or an organisation's.
- `fetch_isbn`: Open Library edition record, author names from its search API
  (one request) or the author records.
- `fetch_arxiv`: the arXiv Atom API; the caller follows the journal DOI when
  the entry has one.
- `crossref_search` / `openalex_search`: bibliographic title search; the
  caller decides acceptance.
"""

from __future__ import annotations

import functools
import json
import re
import xml.etree.ElementTree as ET
from urllib.parse import urlsplit
from typing import Any, Awaitable, Callable, TypeVar

from engine.bibliography.csl import NAME_VARIABLES, ORGANIZATIONAL, PERSONAL, clean_text, csl_type, date_parts, parse_name
from engine.bibliography.http import BibHttp, LookupFailed, build_url
from engine.bibliography.identifiers import InvalidIdentifier, normalize_doi

CSL_ACCEPT = "application/vnd.citationstyles.csl+json"
DATACITE_ACCEPT = "application/vnd.datacite.datacite+json"
# Where doi.org hands a DataCite DOI's content negotiation.
DATACITE_HOST = "data.crosscite.org"
SEARCH_ROWS = 5
_MAX_AUTHOR_LOOKUPS = 6


T = TypeVar("T")


def _shape_guard(fn: Callable[..., Awaitable[T]]) -> Callable[..., Awaitable[T]]:
    """A provider answer of an unexpected shape (a list where an object was
    promised, a string for an author list) is a failed lookup like any other,
    never an exception that ends the whole resolution."""

    @functools.wraps(fn)
    async def wrapper(*args: Any, **kwargs: Any) -> T:
        try:
            return await fn(*args, **kwargs)
        except (AttributeError, TypeError, KeyError, IndexError, ValueError) as exc:
            raise LookupFailed(f"{fn.__name__}: unexpected answer ({type(exc).__name__})") from exc

    return wrapper


def _json(text: str) -> Any:
    try:
        return json.loads(text)
    except ValueError as exc:
        raise LookupFailed("provider answered with invalid JSON") from exc


# ------------------------------------------------------------------- DOI
@_shape_guard
async def fetch_doi(http: BibHttp, doi: str) -> dict[str, Any] | None:
    resp = await http.get(build_url("doi.org", doi), accept=CSL_ACCEPT)
    if not resp.ok:
        return None
    data = _json(resp.text)
    if not isinstance(data, dict) or not clean_text(data.get("title")):
        return None
    data.setdefault("DOI", doi)
    if urlsplit(resp.url).hostname == DATACITE_HOST and _comma_literals(data):
        # DataCite's CSL writes a person without family/given and an organisation alike, as a
        # literal; its own record says which is which (issue #426).
        try:
            native = await http.get(build_url("doi.org", doi), accept=DATACITE_ACCEPT)
            record = _json(native.text) if native.ok else None
            if isinstance(record, dict):
                data = with_datacite_name_types(data, record)
        except (LookupFailed, TypeError, AttributeError):  # the CSL is the record; the kinds only refine it
            pass
    return data


def _comma_literals(item: dict[str, Any]) -> bool:
    return any(
        isinstance(name, dict) and re.fullmatch(r"[^,]+, [^,]+", str(name.get("literal") or "").strip())
        for var in NAME_VARIABLES for name in (item.get(var) if isinstance(item.get(var), list) else [])
    )


def with_datacite_name_types(item: dict[str, Any], record: dict[str, Any]) -> dict[str, Any]:
    """`item` (DataCite's CSL) with each literal name marked with the `nameType`
    DataCite's own `record` gives the creator or contributor of that name
    (`Personal`/`Organizational`, read by `csl.normalize_item`); a name the
    record does not type is left as it is."""
    types: dict[str, str] = {}
    for person in [*(record.get("creators") or []), *(record.get("contributors") or [])]:
        if isinstance(person, dict) and person.get("nameType") in (PERSONAL, ORGANIZATIONAL):
            types.setdefault(clean_text(person.get("name")), person["nameType"])
    out = dict(item)
    for var in NAME_VARIABLES:
        names = item.get(var)
        if not isinstance(names, list):
            continue
        out[var] = [
            {**name, "nameType": types[literal]}
            if isinstance(name, dict) and (literal := clean_text(name.get("literal"))) in types
            else name
            for name in names
        ]
    return out


# ------------------------------------------------------------------ ISBN
_OL_AUTHOR_KEY = re.compile(r"^/authors/(OL\d+A)$")
_OL_WORK_KEY = re.compile(r"^/works/(OL\d+W)$")


@_shape_guard
async def fetch_isbn(http: BibHttp, isbn: str) -> dict[str, Any] | None:
    resp = await http.get(build_url("openlibrary.org", "isbn", f"{isbn}.json"))
    if not resp.ok:
        return None
    edition = _json(resp.text)
    if not isinstance(edition, dict) or not clean_text(edition.get("title")):
        return None
    item: dict[str, Any] = {"type": "book", "title": clean_text(edition.get("title")), "ISBN": isbn}
    if clean_text(edition.get("subtitle")):
        item["subtitle"] = clean_text(edition["subtitle"])
    for var, key in (("publisher", "publishers"), ("publisher-place", "publish_places")):
        if clean_text(edition.get(key)):
            item[var] = clean_text(edition[key])
    year = re.search(r"\b(1[5-9]\d\d|20\d\d)\b", str(edition.get("publish_date") or ""))
    if year:
        item["issued"] = date_parts(year.group(1))
    if edition.get("number_of_pages"):
        item["number-of-pages"] = str(edition["number_of_pages"])
    if clean_text(edition.get("edition_name")):
        item["edition"] = clean_text(edition["edition_name"])
    names = await _open_library_authors(http, isbn, edition)
    if names:
        item["author"] = names
    key = str(edition.get("key") or "")
    if re.fullmatch(r"/books/OL\d+M", key):
        item["URL"] = f"https://openlibrary.org{key}"
    return item


async def _open_library_authors(http: BibHttp, isbn: str, edition: dict[str, Any]) -> list[dict[str, str]]:
    search = await http.get(build_url("openlibrary.org", "search.json", query={"isbn": isbn, "fields": "author_name"}))
    if search.ok:
        docs = (_json(search.text) or {}).get("docs") or []
        names = [n for n in (parse_name(str(a)) for a in (docs[0].get("author_name") or [] if docs else [])) if n]
        if names:
            return names
    keys = [a.get("key") for a in edition.get("authors") or [] if isinstance(a, dict)]
    if not keys:
        work = next((w.get("key") for w in edition.get("works") or [] if isinstance(w, dict)), None)
        match = _OL_WORK_KEY.match(str(work or ""))
        if match:
            resp = await http.get(build_url("openlibrary.org", "works", f"{match.group(1)}.json"))
            if resp.ok:
                data = _json(resp.text) or {}
                keys = [(a.get("author") or {}).get("key") for a in data.get("authors") or [] if isinstance(a, dict)]
    names: list[dict[str, str]] = []
    for key in keys[:_MAX_AUTHOR_LOOKUPS]:
        match = _OL_AUTHOR_KEY.match(str(key or ""))
        if not match:
            continue
        resp = await http.get(build_url("openlibrary.org", "authors", f"{match.group(1)}.json"))
        if resp.ok:
            name = parse_name(clean_text((_json(resp.text) or {}).get("name")))
            if name:
                names.append(name)
    return names


# ----------------------------------------------------------------- arXiv
_ATOM = "{http://www.w3.org/2005/Atom}"
_ARXIV = "{http://arxiv.org/schemas/atom}"


@_shape_guard
async def fetch_arxiv(http: BibHttp, arxiv_id: str) -> tuple[dict[str, Any] | None, str | None]:
    """(CSL item of the preprint, DOI of the published version or None)."""
    url = build_url("export.arxiv.org", "api", "query", query={"id_list": arxiv_id, "max_results": "1"})
    resp = await http.get(url, accept="application/atom+xml")
    if not resp.ok:
        return None, None
    try:
        root = ET.fromstring(resp.text)
    except ET.ParseError as exc:
        raise LookupFailed("arXiv answered with invalid XML") from exc
    entry = root.find(f"{_ATOM}entry")
    if entry is None:
        return None, None
    entry_id = entry.findtext(f"{_ATOM}id") or ""
    title = clean_text(entry.findtext(f"{_ATOM}title"))
    if not title or "/api/errors" in entry_id or title.lower() == "error":
        return None, None
    item: dict[str, Any] = {
        "type": "article", "title": title, "publisher": "arXiv", "number": f"arXiv:{arxiv_id}",
        "URL": f"https://arxiv.org/abs/{arxiv_id}", "DOI": f"10.48550/arXiv.{arxiv_id}",
    }
    names = [parse_name(clean_text(a.findtext(f"{_ATOM}name"))) for a in entry.findall(f"{_ATOM}author")]
    if any(names):
        item["author"] = [n for n in names if n]
    published = re.match(r"(\d{4})-(\d{2})-(\d{2})", entry.findtext(f"{_ATOM}published") or "")
    if published:
        item["issued"] = date_parts(*published.groups())
    journal_doi = None
    raw_doi = entry.findtext(f"{_ARXIV}doi")
    if raw_doi:
        try:
            journal_doi = normalize_doi(raw_doi.split()[0])
        except InvalidIdentifier:
            journal_doi = None
    return item, journal_doi


# ---------------------------------------------------------------- search
@_shape_guard
async def crossref_search(http: BibHttp, title: str, *, author: str | None = None) -> list[dict[str, Any]]:
    query = {
        "query.bibliographic": title[:300],
        "rows": str(SEARCH_ROWS),
        "select": "DOI,title,subtitle,short-title,author,editor,issued,type,container-title",
    }
    if author:
        query["query.author"] = author[:100]
    resp = await http.get(build_url("api.crossref.org", "works", query=query))
    if not resp.ok:
        return []
    items = ((_json(resp.text) or {}).get("message") or {}).get("items") or []
    return [i for i in items if isinstance(i, dict)]


@_shape_guard
async def openalex_search(http: BibHttp, title: str, *, api_key: str | None = None) -> list[dict[str, Any]]:
    query = {
        "search": title[:300],
        "per-page": str(SEARCH_ROWS),
        "select": "doi,title,publication_year,authorships,type,primary_location,biblio",
    }
    # Without a key OpenAlex shares a small daily budget per IP address.
    secret = {"api_key": api_key} if api_key else None
    resp = await http.get(build_url("api.openalex.org", "works", query=query), secret_query=secret)
    if not resp.ok:
        return []
    results = (_json(resp.text) or {}).get("results") or []
    return [_openalex_to_csl(r) for r in results if isinstance(r, dict) and r.get("title")]


def _openalex_to_csl(work: dict[str, Any]) -> dict[str, Any]:
    item: dict[str, Any] = {"type": csl_type(work.get("type")), "title": clean_text(work.get("title"))}
    names = [parse_name(clean_text((a.get("author") or {}).get("display_name"))) for a in work.get("authorships") or [] if isinstance(a, dict)]
    if any(names):
        item["author"] = [n for n in names if n]
    if work.get("publication_year"):
        item["issued"] = date_parts(work["publication_year"])
    source = ((work.get("primary_location") or {}).get("source") or {}).get("display_name")
    if source:
        item["container-title"] = clean_text(source)
    biblio = work.get("biblio") or {}
    if biblio.get("volume"):
        item["volume"] = str(biblio["volume"])
    if biblio.get("issue"):
        item["issue"] = str(biblio["issue"])
    if biblio.get("first_page"):
        item["page"] = "-".join(str(p) for p in (biblio.get("first_page"), biblio.get("last_page")) if p)
    if work.get("doi"):
        try:
            item["DOI"] = normalize_doi(str(work["doi"]))
        except InvalidIdentifier:
            pass
    return item
