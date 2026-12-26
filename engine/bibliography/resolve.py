"""The resolver: one source file in, one CSL-JSON record with a status out.

Steps, first hit wins (`resolve_file`):

1. DOI: embedded in the PDF's XMP/metadata or printed on the first two pages
   (before any references heading) -> doi.org content negotiation -> `verified`.
2. arXiv id stamped on the first page -> arXiv API; its journal DOI through
   step 1 when it has one -> `verified`.
3. ISBN on the front matter (or a copyright-context back page) -> Open
   Library -> `verified`.
4. Crossref `query.bibliographic` with the title candidates (metadata title,
   largest-font title of pages 1-2) -> `suggested`; acceptance is strict
   (`_search_hit_accepted`), and a hit whose DOI record agrees on the full
   title, the first author and the year printed on the first pages is
   `verified` (`_search_hit_confident`).
5. LLM extraction from the first pages (the paper-mode reference prompt): its
   DOI through step 1, its title (and first author) through step 4.
6. OpenAlex title search with every title so far (finds what Crossref does
   not index: NeurIPS/ICLR papers, repository copies, DataCite DOIs).
7. The LLM's record as `suggested` when it names authors (editors), else
   `missing` (record None; callers fall back to `record_from_filename`).

Only `verified` and `manual` records are cited as they are: a book cites a
`suggested` one by its file name until the user confirms it (issue #241,
`engine.assemble.records.SourceItems`).

Crossref runs before OpenAlex and before the LLM's record is taken because a
publisher's deposit is the better record of the same work.

Every identifier hit must name the document itself, not a work it cites:
the record's title has to be printed on the first pages or agree with a
title candidate (`_names_document`), which is what stops a paper's
proceedings ISBN or a cited book's ISBN from becoming its record.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable, Literal, Mapping

import httpx

from engine.agents.base import Agent
from engine.agents.models import BibEntry
from engine.bibliography import providers
from engine.bibliography.bibtex import parse_bibtex
from engine.bibliography.csl import (
    clean_text,
    compact_title,
    date_parts,
    first_family,
    is_substantive,
    item_year,
    merge_names,
    name_in_text,
    normalize_item,
    personal_families,
    readable_stem,
    title_in_text,
    title_similarity,
    years_in_text,
)
from engine.bibliography.document import FIRST_PAGES, DocumentText, Reading, read_document
from engine.bibliography.http import MISS_TTL_S, BibHttp, LookupFailed
from engine.bibliography.identifiers import (
    InvalidIdentifier,
    IsbnHit,
    cut_at_references,
    find_arxiv_ids,
    find_dois,
    find_isbns,
    normalize_arxiv,
    normalize_doi,
    normalize_isbn,
)
from engine.config import BibSettings
from engine.llm.client import LLMClient
from engine.llm.provider_errors import is_unknown_model, scrub
from engine.retrieval.extract import Extractor
from engine.util.fs import atomic_write_json, sha256_file

Status = Literal["verified", "suggested", "manual", "missing"]
Source = Literal["doi", "isbn", "arxiv", "crossref-search", "openalex-search", "llm", "bibtex"]

RESOLVER_VERSION = 3  # bump when a change should invalidate cached whole-file results
TITLE_MIN_SIMILARITY = 0.9
CONFIDENT_TITLE_SIMILARITY = 0.97
PRINTED_TITLE_MIN_SIMILARITY = 0.6
PRINTED_TITLE_MIN_CHARS = 25
NAMES_DOCUMENT_SIMILARITY = 0.85
SHORT_TITLE_MIN_CHARS = 6  # a title shorter than `title_in_text` checks counts as a line of its own
MAX_DOIS = 4
MAX_ISBNS = 3
MAX_TITLE_QUERIES = 3
OPENING_CHARS = 2500
REFERENCE = Agent("paper/reference", BibEntry, "bibliography.reference", role="mini", temperature=0.0)


@dataclass
class ResolveResult:
    record: dict[str, Any] | None
    status: Status
    source: Source | None = None
    identifiers: dict[str, list[str]] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    # Lookups that failed for a transient reason (network, 429/5xx): a later
    # retry may do better than this result. Empty when every step answered.
    lookup_errors: list[str] = field(default_factory=list)
    # Why the file's pages gave little or nothing to resolve from (`engine.bibliography.document.Reading`).
    reading: Reading | None = None

    def to_json(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> "ResolveResult":
        return cls(
            record=data.get("record"), status=data["status"], source=data.get("source"),
            identifiers={k: list(v) for k, v in (data.get("identifiers") or {}).items()},
            notes=list(data.get("notes") or []), lookup_errors=list(data.get("lookup_errors") or []),
            reading=data.get("reading"),
        )

    def with_id(self, id: str | None) -> "ResolveResult":
        if id is not None and self.record is not None:
            self.record = {**self.record, "id": id}
        return self


def from_bibtex(text: str, *, id: str | None = None) -> ResolveResult:
    """The first entry of a pasted BibTeX snippet as a `manual` record.
    Raises `ValueError` when there is no usable entry."""
    items = parse_bibtex(text)
    if not items:
        raise ValueError("no BibTeX entry with a title found")
    item = normalize_item(items[0], id=id if id is not None else items[0].get("id"))
    return ResolveResult(item, "manual", "bibtex", identifiers=_item_identifiers(item))


def _item_identifiers(item: Mapping[str, Any]) -> dict[str, list[str]]:
    return {key: [str(item[var])] for key, var in (("doi", "DOI"), ("isbn", "ISBN")) if item.get(var)}


class Resolver:
    """Resolves files and identifiers. One instance can serve many calls
    (it owns one HTTP client); close it with `aclose()` or `async with`."""

    def __init__(
        self,
        settings: BibSettings,
        *,
        llm: LLMClient | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        http: BibHttp | None = None,
    ) -> None:
        self.settings = settings
        self.llm = llm
        self.http = http or BibHttp(settings, transport=transport)

    async def aclose(self) -> None:
        await self.http.aclose()

    async def __aenter__(self) -> "Resolver":
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.aclose()

    # ------------------------------------------------------ identifier entries
    async def from_doi(self, doi: str, *, id: str | None = None) -> ResolveResult:
        doi = normalize_doi(doi)
        return await self._identifier(id, {"doi": [doi]}, "doi", lambda: providers.fetch_doi(self.http, doi))

    async def from_isbn(self, isbn: str, *, id: str | None = None) -> ResolveResult:
        isbn = normalize_isbn(isbn)
        return await self._identifier(id, {"isbn": [isbn]}, "isbn", lambda: providers.fetch_isbn(self.http, isbn))

    async def from_arxiv(self, arxiv_id: str, *, id: str | None = None) -> ResolveResult:
        arxiv_id = normalize_arxiv(arxiv_id)

        async def fetch() -> dict[str, Any] | None:
            item, journal_doi = await providers.fetch_arxiv(self.http, arxiv_id)
            if journal_doi:
                journal = await providers.fetch_doi(self.http, journal_doi)
                if journal is not None:
                    return journal
            return item

        return await self._identifier(id, {"arxiv": [arxiv_id]}, "arxiv", fetch)

    async def _identifier(
        self, id: str | None, identifiers: dict[str, list[str]], source: Source,
        fetch: Callable[[], Awaitable[Mapping[str, Any] | None]],
    ) -> ResolveResult:
        result = ResolveResult(None, "missing", identifiers=identifiers)
        try:
            raw = await fetch()
        except LookupFailed as exc:
            result.lookup_errors.append(f"{source}: {exc}")
            return result
        if raw is None:
            result.notes.append(f"{source}: no record found")
            return result
        result.record, result.status, result.source = normalize_item(raw, id=id, split_literal_names=True), "verified", source
        return result

    # ------------------------------------------------------------------ file
    async def resolve_file(self, path: Path, *, id: str | None = None, scans: Extractor | None = None) -> ResolveResult:
        """Resolve one source file. `id` becomes the record's CSL `id` (the KB
        `source_id`). `scans`: the KB's extractor, which OCRs pages without a
        text layer (`read_document`). Whole-file results are cached by content
        hash and, for a scan, by how it was read."""
        path = Path(path)
        doc = await asyncio.to_thread(read_document, path)
        sha256 = await asyncio.to_thread(sha256_file, path)
        scan = doc.reading == "scan"
        cache_path = self._result_cache_path(sha256, await asyncio.to_thread(_read_tag, scans) if scan else "")
        cached = await asyncio.to_thread(_read_result, cache_path)
        if cached is not None:
            return cached.with_id(id)
        if scan and scans is not None:  # OCR only what the cache did not answer
            doc = await asyncio.to_thread(read_document, path, scans=scans)
        result = ResolveResult(None, "missing", reading=doc.reading, notes=list(doc.warnings))
        try:
            async with asyncio.timeout(self.settings.timeout_s):
                await self._resolve(doc, result)
        except TimeoutError:
            # Whatever was accepted before the deadline stands; a retry may do better.
            result.lookup_errors.append(f"resolver deadline of {self.settings.timeout_s:g} s exceeded")
        # A failed OCR page may read next time: like a failed lookup, not cached.
        if not result.lookup_errors and doc.reading != "ocr-failed" and cache_path is not None:
            await asyncio.to_thread(_write_result, cache_path, result)
        return result.with_id(id)

    def _result_cache_path(self, sha256: str, read: str) -> Path | None:
        if self.settings.cache_dir is None:
            return None
        model = self.llm.settings.resolve(REFERENCE.role) if self.llm is not None else "-"
        key = hashlib.sha256(
            f"v{RESOLVER_VERSION}:{sha256}:lookup={int(self.settings.lookup)}:openalex={int(self.settings.openalex)}:llm={model}{read}".encode()
        ).hexdigest()
        return self.settings.cache_dir / "files" / key[:2] / f"{key}.json"

    async def _resolve(self, doc: DocumentText, result: ResolveResult) -> ResolveResult:
        front = cut_at_references(doc.front_text(2))
        dois = list(dict.fromkeys(doc.embedded_dois + find_dois(front)))
        page_one = next((t for n, t in doc.pages if n == 1), "")
        arxiv_ids = find_arxiv_ids(page_one + "\n" + " ".join(doc.metadata.values()))
        isbns = _book_isbns(doc)
        result.identifiers = {
            k: v for k, v in (("doi", dois), ("arxiv", arxiv_ids), ("isbn", [h.isbn for h in isbns])) if v
        }
        steps = (
            (self.settings.lookup, self._by_doi, dois[:MAX_DOIS]),
            (self.settings.lookup, self._by_arxiv, arxiv_ids[:2]),
            (self.settings.lookup, self._by_isbn, [h.isbn for h in isbns[:MAX_ISBNS]]),
        )
        for enabled, step, values in steps:
            for value in values if enabled else ():
                if await step(doc, value, result):
                    return result
        titles = doc.title_candidates[:MAX_TITLE_QUERIES]
        tried: set[tuple[str, str]] = set()
        if self.settings.lookup and await self._search(doc, "crossref-search", titles, tried, result):
            return result
        llm_item = await self._by_llm(doc, result) if self.llm is not None else None
        if result.record is not None:
            return result
        if llm_item is not None and llm_item.get("title"):
            titles = [*titles, llm_item["title"]]
            author = first_family(llm_item) or None
            if self.settings.lookup and await self._search(doc, "crossref-search", titles[-1:], tried, result, author=author):
                return result
        if self.settings.lookup and self.settings.openalex and await self._search(doc, "openalex-search", titles, tried, result):
            return result
        if llm_item is not None:
            if _llm_item_usable(llm_item, doc):
                self._accept(result, llm_item, "suggested", "llm")
            else:
                result.notes.append("llm: no usable record in the opening text")
        return result

    # ----------------------------------------------------------------- steps
    async def _lookup(self, result: ResolveResult, label: str, coro: Any) -> Any:
        try:
            return await coro
        except LookupFailed as exc:
            result.lookup_errors.append(f"{label}: {exc}")
            return None

    def _accept(self, result: ResolveResult, raw: Mapping[str, Any], status: Status, source: Source) -> bool:
        result.record, result.status, result.source = normalize_item(raw, split_literal_names=True), status, source
        return True

    async def _by_doi(self, doc: DocumentText, doi: str, result: ResolveResult, *, source: Source = "doi") -> bool:
        raw = await self._lookup(result, f"doi {doi}", providers.fetch_doi(self.http, doi))
        if raw is None:
            return False
        if not _names_document(raw, doc):
            result.notes.append(f"DOI {doi} names another work: {clean_text(raw.get('title'))[:120]!r}")
            return False
        return self._accept(result, raw, "verified", source)

    async def _by_arxiv(self, doc: DocumentText, arxiv_id: str, result: ResolveResult) -> bool:
        found = await self._lookup(result, f"arxiv {arxiv_id}", providers.fetch_arxiv(self.http, arxiv_id))
        if not found or found[0] is None:
            return False
        item, journal_doi = found
        if journal_doi and await self._by_doi(doc, journal_doi, result, source="arxiv"):
            return True
        if not _names_document(item, doc):
            result.notes.append(f"arXiv {arxiv_id} names another work: {clean_text(item.get('title'))[:120]!r}")
            return False
        return self._accept(result, item, "verified", "arxiv")

    async def _by_isbn(self, doc: DocumentText, isbn: str, result: ResolveResult) -> bool:
        raw = await self._lookup(result, f"isbn {isbn}", providers.fetch_isbn(self.http, isbn))
        if raw is None:
            return False
        if not _names_document(raw, doc):
            result.notes.append(f"ISBN {isbn} names another work: {clean_text(raw.get('title'))[:120]!r}")
            return False
        return self._accept(result, raw, "verified", "isbn")

    async def _search(
        self, doc: DocumentText, source: Source, titles: list[str], tried: set[tuple[str, str]], result: ResolveResult,
        *, author: str | None = None,
    ) -> bool:
        """Title search on one service; the first hit that passes
        `_search_hit_accepted` wins, completed from doi.org when it has a DOI."""
        for title in titles:
            key = compact_title(title)
            if len(key) < 10 or (source, key) in tried:
                continue
            tried.add((source, key))
            if source == "crossref-search":
                search = providers.crossref_search(self.http, title, author=author)
            else:
                search = providers.openalex_search(self.http, title, api_key=self.settings.openalex_api_key)
            for hit in await self._lookup(result, source, search) or []:
                if not _search_hit_accepted(title, hit, doc):
                    continue
                raw: Mapping[str, Any] = hit
                doi = hit.get("DOI")
                if doi:  # the full record (container, pages, ...) from the DOI
                    try:
                        full = await self._lookup(result, f"doi {doi}", providers.fetch_doi(self.http, normalize_doi(str(doi))))
                    except InvalidIdentifier:
                        full = None
                    if full is not None and compact_title(clean_text(full.get("title"))).startswith(compact_title(clean_text(hit.get("title")))):
                        raw = full
                confident = raw is not hit and _search_hit_confident(title, raw, doc)
                result.notes.append(f"{source} {'verified' if confident else 'suggested'} for title {title[:120]!r}")
                return self._accept(result, raw, "verified" if confident else "suggested", source)
        return False

    async def _by_llm(self, doc: DocumentText, result: ResolveResult) -> dict[str, Any] | None:
        """The LLM's record of the opening pages (CSL), after trying the DOI it
        read; None when the model could not be asked or saw no text."""
        assert self.llm is not None
        opening = doc.opening_text(OPENING_CHARS)
        if not opening.strip():
            result.notes.append("llm: no text to read")
            return None
        try:
            entry = await REFERENCE.run(self.llm, {"file_name": doc.path.name, "opening_text": opening})
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - the model is one optional step among several
            if is_unknown_model(exc):
                # Not a service that did not answer: asking again cannot help (issue #433).
                result.notes.append(f"llm: the endpoint does not offer the model ({scrub(str(exc), 200)})")
            else:
                result.lookup_errors.append(f"llm: {scrub(str(exc), 200)}")
            return None
        if self.settings.lookup and entry.doi:
            try:
                doi = normalize_doi(entry.doi)
            except InvalidIdentifier:
                doi = None
            if doi and doi not in result.identifiers.get("doi", []):
                result.identifiers.setdefault("doi", []).append(doi)
                await self._by_doi(doc, doi, result)
        return bib_entry_to_csl(entry)


# ------------------------------------------------------------- acceptance
def _names_document(item: Mapping[str, Any], doc: DocumentText) -> bool:
    """The record is the document itself: its title (or its title with the
    subtitle) is printed on the first pages, or agrees with one of the
    document's title candidates. A document without candidates - an OCR'd
    scan, whose text has no font sizes (issue #401) - may also show a short
    title as a line of its own before any references heading, as on a title
    page, when the record's first author or year is printed there too."""
    title = clean_text(item.get("title"))
    if not title:
        return False
    front = doc.front_text(3)
    subtitle = clean_text(item.get("subtitle"))
    if title_in_text(title, front) or (subtitle and title_in_text(f"{title}: {subtitle}", front, main_title=False)):
        return True
    if not doc.title_candidates:
        opening = cut_at_references(front)
        key = compact_title(title)
        year = item_year(item)
        if (
            len(key) >= SHORT_TITLE_MIN_CHARS
            and any(compact_title(line) == key for line in opening.splitlines())
            and (name_in_text(first_family(item), opening) or (year is not None and year in years_in_text(opening)))
        ):
            return True
    return any(title_similarity(candidate, item) >= NAMES_DOCUMENT_SIMILARITY for candidate in doc.title_candidates)


def _search_hit_accepted(title: str, hit: Mapping[str, Any], doc: DocumentText) -> bool:
    """Strict, because a search always returns something:

    - the titles agree (`TITLE_MIN_SIMILARITY` against the record's full
      title, never just its part before a colon), or the record's full title
      (at least `PRINTED_TITLE_MIN_CHARS` letters and no shorter than the
      query) is printed on the first pages while the query is at least
      `PRINTED_TITLE_MIN_SIMILARITY` like it (the heuristic caught only part
      of a multi-line title);
    - one of the record's first three authors (editors) is named on the
      first pages or in the PDF's Author field;
    - the record's year (+-1, online-first vs print) is printed on the first
      pages, unless they print no year at all: this rejects later reprints
      and collected-works editions of the same title.
    """
    front = doc.front_text(2)
    similarity = title_similarity(title, hit, main_title=False)
    if similarity < TITLE_MIN_SIMILARITY:
        # Only a longer, distinctive record title can complete a partial
        # query: "Service Science" is printed on every page of a paper called
        # "Service Science and S-D Logic".
        record_title = clean_text(hit.get("title"))
        record_key, query_key = compact_title(record_title), compact_title(title)
        if (
            similarity < PRINTED_TITLE_MIN_SIMILARITY
            or len(record_key) < max(PRINTED_TITLE_MIN_CHARS, len(query_key))
            or not title_in_text(record_title, front, main_title=False)
        ):
            return False
    evidence = front + "\n" + doc.metadata.get("author", "")
    if not any(name_in_text(family, evidence) for family in personal_families(hit)):
        return False
    year = item_year(hit)
    printed_years = years_in_text(front)
    return year is None or not printed_years or any(abs(year - y) <= 1 for y in printed_years)


def _search_hit_confident(title: str, record: Mapping[str, Any], doc: DocumentText) -> bool:
    """A title-search hit that stands as `verified` without the user's
    confirmation: on top of `_search_hit_accepted`, the record is the
    publisher's deposit behind its DOI (the caller passes only that), its full
    title agrees almost exactly with the query (`CONFIDENT_TITLE_SIMILARITY`)
    and is printed on the first pages (a query read by the LLM or taken from
    the PDF metadata proves nothing by itself), its first author (editor) is named on the first pages themselves - not only
    in the PDF's Author field - and its year (+-1) is printed there. Anything
    less stays `suggested`: a search always returns something."""
    front = doc.front_text(2)
    if title_similarity(title, record, main_title=False) < CONFIDENT_TITLE_SIMILARITY:
        return False
    if not title_in_text(clean_text(record.get("title")), front, main_title=False):
        return False  # the query came from the LLM or the metadata, not from the page
    first = personal_families(record, limit=1)
    if not first or not name_in_text(first[0], front):
        return False
    year = item_year(record)
    return year is not None and any(abs(year - y) <= 1 for y in years_in_text(front))


def _llm_item_usable(item: Mapping[str, Any], doc: DocumentText) -> bool:
    """The LLM's record is worth suggesting: it names the work's authors
    (editors) and its title is more than the file name read back. A record
    without names ("Online Companion. 2018.") is worse than the file-name
    fallback and would still have to be completed by hand."""
    if not is_substantive(item) or not any(item.get(var) for var in ("author", "editor")):
        return False
    return compact_title(item.get("title", "")) != compact_title(readable_stem(doc.path.name))


def _book_isbns(doc: DocumentText) -> list[IsbnHit]:
    """ISBNs that can be the document's own: the front pages (copyright page)
    and, for book-length documents, a back cover that reads like an imprint.
    The rest of a short document is body text and references."""
    book = doc.page_count > 40
    front_limit = FIRST_PAGES if book else 2
    pages = [(n, t) for n, t in doc.pages if n <= front_limit]
    hits = find_isbns(pages)
    if book:
        back = [(n - doc.page_count - 1, t) for n, t in doc.pages if n > FIRST_PAGES]
        hits += [h for h in find_isbns(back) if h.copyright_context and h.isbn not in {x.isbn for x in hits}]
    return hits


# ---------------------------------------------------------------- mapping
_ENTRY_TYPES = {
    "article": "article-journal", "book": "book", "inproceedings": "paper-conference", "report": "report",
    "thesis": "thesis", "online": "webpage", "misc": "document", "chapter": "chapter", "incollection": "chapter",
}


def bib_entry_to_csl(entry: BibEntry) -> dict[str, Any]:
    """The LLM's `BibEntry` as a CSL item (normalised)."""
    kind = _ENTRY_TYPES.get(entry.entry_type.strip().lower(), "document")
    item: dict[str, Any] = {"type": kind, "title": clean_text(entry.title)}
    names = merge_names(a for a in entry.authors if a.strip())
    if names:
        item["author"] = names
    year = "".join(ch for ch in entry.year if ch.isdigit())[:4]
    if len(year) == 4:
        item["issued"] = date_parts(year)
    if entry.venue.strip():
        item["container-title" if kind in {"article-journal", "paper-conference", "chapter"} else "collection-title"] = clean_text(entry.venue)
    if entry.publisher.strip():
        item["publisher"] = clean_text(entry.publisher)
    if entry.url.strip():
        item["URL"] = entry.url.strip()
    if entry.doi.strip():
        item["DOI"] = entry.doi.strip()
    return normalize_item(item)


def _write_result(path: Path, result: ResolveResult) -> None:
    try:
        atomic_write_json(path, result.to_json())
    except OSError:
        pass  # a cache may only make resolution cheaper, never fail it


def _read_tag(scans: Extractor | None) -> str:
    """How a scan is read, as part of its result's cache key (#401): a scan resolved without OCR
    is resolved again once OCR is on, and again in another OCR language or Tesseract. A file with
    a text layer keeps the key it had before (no tag)."""
    if scans is None:
        return ":reading=scan"
    return f":ocr={scans.options.ocr_lang}:{scans.tesseract_version()}:note={int(bool(scans.options.ocr_note))}"


def _read_result(path: Path | None) -> ResolveResult | None:
    """A cached whole-file result; a `missing` one only while it is younger
    than the lookup miss TTL (the services may know the work by now)."""
    if path is None or not path.exists():
        return None
    try:
        result = ResolveResult.from_json(json.loads(path.read_text(encoding="utf-8")))
        if result.status == "missing" and time.time() - path.stat().st_mtime > MISS_TTL_S:
            return None
        return result
    except (OSError, ValueError, KeyError, TypeError):
        return None
