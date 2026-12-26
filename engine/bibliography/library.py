"""A person's reference library (a Zotero, Citavi, EndNote or Mendeley export) read into CSL-JSON
records, and each record matched to the sources a project already has.

    from engine.bibliography.library import parse_library, match_library, SourceRef

    library = parse_library(text, file_name="moje.bib")          # -> Library (format, entries)
    matches = match_library(library.entries, [SourceRef(id, record_or_none, file_name), ...])

**Formats**: BibTeX (`.bib`), CSL-JSON (`.json`: a list of items, or `{"items": [...]}`) and RIS
(`.ris`, `.txt`), told apart by the file name and then by the content. No account, no network.
At most `MAX_LIBRARY_BYTES` and `MAX_LIBRARY_ENTRIES`; an entry that cannot be read is skipped and
counted (`unreadable`), the reading goes on at the next one.

**Matching**, one source per entry at most and one entry per source. A wrong record silently
given to a source is the worst outcome, so `sure` is kept for what cannot be two works:

1. the same DOI - `sure`; the same ISBN - `sure` when neither side is a part of a book (a chapter
   carries its book's ISBN) or the titles agree too;
2. the same title (whole titles, at least `TITLE_SURE` alike, folded and without punctuation) and
   the same year, or no year on either side but the same first author - `sure`, unless the two
   records name different DOIs or ISBNs (then not sure);
3. anything weaker - a title alike with a year missing on one side or different, a title only
   `TITLE_DOUBT` alike, a source without a record by its file name - not sure (the author
   confirms).

The best-scoring pairs are taken first, identifiers before titles.

`reference_key` names a record for "is this one already listed": its DOI, ISBN, or its folded title,
year and first author - exact, never fuzzy.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Mapping, Sequence

from engine.bibliography.bibtex import read_bibtex
from engine.bibliography.csl import (
    clean_text,
    compact_title,
    first_family,
    fold,
    item_year,
    normalize_item,
    readable_stem,
    title_similarity,
)
from engine.bibliography.identifiers import InvalidIdentifier, normalize_doi, normalize_isbn
from engine.bibliography.ris import parse_ris

Format = Literal["bibtex", "csljson", "ris"]
Basis = Literal["doi", "isbn", "title", "file_name"]

MAX_LIBRARY_BYTES = 10 * 1024 * 1024
MAX_LIBRARY_ENTRIES = 5000
TITLE_SURE = 0.92
TITLE_DOUBT = 0.8
_PART_TYPES = frozenset({"chapter", "paper-conference", "entry-encyclopedia", "entry-dictionary", "entry"})


class UnreadableLibrary(ValueError):
    """The text is none of the formats, or is over the limits."""


@dataclass(frozen=True)
class Library:
    format: Format
    entries: list[dict[str, Any]]
    """Normalised CSL items with a title; each `id` is the export's key (or `entry-<n>`)."""
    skipped: int
    """Entries the export had that carry no title (nothing to cite)."""
    unreadable: int = 0
    """Entries that could not be read at all."""


@dataclass(frozen=True)
class SourceRef:
    id: str
    record: Mapping[str, Any] | None
    file_name: str


@dataclass(frozen=True)
class LibraryMatch:
    entry: int
    source: str | None
    basis: Basis | None = None
    sure: bool = False
    score: float = 0.0


def detect_format(text: str, file_name: str = "") -> Format:
    suffix = Path(file_name).suffix.lower()
    if suffix in {".bib", ".bibtex"}:
        return "bibtex"
    if suffix == ".json":
        return "csljson"
    if suffix == ".ris":
        return "ris"
    head = text.lstrip("﻿ \t\r\n")[:2000]
    if head.startswith(("[", "{")):
        return "csljson"
    if re.search(r"(?m)^TY  - ", head):
        return "ris"
    if re.search(r"@[A-Za-z]+\s*[{(]", head):
        return "bibtex"
    raise UnreadableLibrary("not a BibTeX, CSL-JSON or RIS export")


def _csl_items(text: str) -> list[dict[str, Any]]:
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise UnreadableLibrary(f"not valid JSON (line {exc.lineno})") from exc
    except RecursionError as exc:
        raise UnreadableLibrary("JSON nested too deeply") from exc
    except ValueError as exc:  # e.g. an integer too long to convert
        raise UnreadableLibrary(f"not readable JSON: {exc}") from exc
    if isinstance(data, Mapping):
        data = data.get("items", [data] if "title" in data else [])
    if not isinstance(data, list):
        raise UnreadableLibrary("CSL-JSON is a list of items")
    return [item for item in data if isinstance(item, Mapping)]


def parse_library(text: str, *, file_name: str = "", format: Format | None = None) -> Library:
    """Read an export. Raises `UnreadableLibrary`."""
    if len(text.encode("utf-8")) > MAX_LIBRARY_BYTES:
        raise UnreadableLibrary(f"over {MAX_LIBRARY_BYTES // (1024 * 1024)} MB")
    fmt = format or detect_format(text, file_name)
    unreadable = 0
    if fmt == "bibtex":
        raw, unreadable, _ = read_bibtex(text, limit=MAX_LIBRARY_ENTRIES)
    elif fmt == "ris":
        raw = parse_ris(text, limit=MAX_LIBRARY_ENTRIES)
    else:
        raw = _csl_items(text)
    if len(raw) > MAX_LIBRARY_ENTRIES:
        raise UnreadableLibrary(f"more than {MAX_LIBRARY_ENTRIES} entries")
    entries = []
    bad = 0
    for index, item in enumerate(raw):
        key = str(item.get("id") or "").strip() or f"entry-{index + 1}"
        try:
            record = normalize_item(item, id=key)
        except (TypeError, ValueError, AttributeError, RecursionError):
            bad += 1
            continue
        if record.get("title"):
            entries.append(record)
    if not raw and not unreadable:
        raise UnreadableLibrary("no entries found")
    return Library(
        format=fmt, entries=entries, skipped=len(raw) - len(entries) - bad, unreadable=unreadable + bad
    )


def _doi(record: Mapping[str, Any]) -> str | None:
    try:
        return normalize_doi(str(record["DOI"])) if record.get("DOI") else None
    except InvalidIdentifier:
        return None


def _isbn(record: Mapping[str, Any]) -> str | None:
    try:
        return normalize_isbn(str(record["ISBN"])) if record.get("ISBN") else None
    except InvalidIdentifier:
        return None


def year_of(record: Mapping[str, Any]) -> int | None:
    """The record's year from its date parts, else from a `raw` or `literal` date ("2019")."""
    year = item_year(record)
    if year is not None:
        return year
    issued = record.get("issued")
    if isinstance(issued, Mapping):
        match = re.search(r"\b(1[5-9]\d\d|20\d\d)\b", f"{issued.get('raw') or ''} {issued.get('literal') or ''}")
        if match:
            return int(match.group(1))
    return None


def reference_key(record: Mapping[str, Any]) -> tuple[str, str]:
    """An exact name for a record: its DOI, else its ISBN (not for a part of a book, which shares
    its book's), else its folded title, year and first author."""
    doi = _doi(record)
    if doi:
        return ("doi", doi)
    isbn = _isbn(record)
    if isbn and str(record.get("type")) not in _PART_TYPES:
        return ("isbn", isbn)
    title = compact_title(str(record.get("title") or ""))
    return ("title", f"{title}|{year_of(record) or ''}|{compact_title(first_family(record))}")


def _words(text: str) -> set[str]:
    """A title's folded words of four letters or more: a cheap overlap check before the costly
    comparison."""
    return set(re.findall(r"\w{4,}", fold(clean_text(text)).lower()))


def _overlap(a: set[str], b: set[str], x: int, y: int) -> bool:
    """Worth the costly comparison: half the long words shared, or - when one side has none -
    titles of about the same length (`x`, `y`: their compact lengths, computed once per title)."""
    if a and b:
        return len(a & b) >= 0.5 * min(len(a), len(b))
    return bool(x and y) and 0.7 <= x / y <= 1.4


def _alike(a: str, b: str) -> float:
    """Whole titles against each other, both ways (never the part before a colon: "Service
    Science" is not "Service Science: a new academic discipline?")."""
    return max(
        title_similarity(a, {"title": b}, main_title=False),
        title_similarity(b, {"title": a}, main_title=False),
    )


def _conflicting(a: Mapping[str, Any], b: Mapping[str, Any]) -> bool:
    """Both name a DOI, or both an ISBN, and they differ."""
    da, db = _doi(a), _doi(b)
    ia, ib = _isbn(a), _isbn(b)
    return bool((da and db and da != db) or (ia and ib and ia != ib))


def match_library(entries: Sequence[Mapping[str, Any]], sources: Sequence[SourceRef]) -> list[LibraryMatch]:
    """One `LibraryMatch` per entry, in entry order (`source` None: no source is it)."""
    candidates: list[LibraryMatch] = []
    by_doi = {d: s for s in sources if s.record and (d := _doi(s.record))}
    by_isbn = {i: s for s in sources if s.record and (i := _isbn(s.record))}
    titled = [
        (s, title, _words(title), len(compact_title(title)))
        for s in sources
        if s.record and s.record.get("title")
        for title in [str(s.record.get("title"))]
    ]
    bare = [
        (s, stem, _words(stem), len(compact_title(stem)))
        for s in sources
        if not (s.record and s.record.get("title"))
        for stem in [readable_stem(s.file_name)]
    ]
    for index, entry in enumerate(entries):
        title = str(entry.get("title") or "")
        doi, isbn = _doi(entry), _isbn(entry)
        if doi and doi in by_doi:
            candidates.append(LibraryMatch(index, by_doi[doi].id, "doi", True, 2.0))
            continue
        if isbn and isbn in by_isbn:
            source = by_isbn[isbn]
            record = source.record or {}
            part = str(entry.get("type")) in _PART_TYPES or str(record.get("type")) in _PART_TYPES
            sure = not part or _alike(title, str(record.get("title") or "")) >= TITLE_SURE
            candidates.append(LibraryMatch(index, source.id, "isbn", sure, 2.0 if sure else 1.5))
            continue
        length = len(compact_title(title))
        if not length:
            continue
        words, year, author = _words(title), year_of(entry), first_family(entry)
        for source, source_title, source_words, source_length in titled:
            if not _overlap(words, source_words, length, source_length):
                continue
            score = _alike(title, source_title)
            if score < TITLE_DOUBT:
                continue
            record = source.record or {}
            source_year = year_of(record)
            same_when = (year is not None and year == source_year) or (
                year is None and source_year is None and bool(author) and author == first_family(record)
            )
            sure = score >= TITLE_SURE and same_when and not _conflicting(entry, record)
            candidates.append(LibraryMatch(index, source.id, "title", sure, score))
        for source, stem, stem_words, stem_length in bare:
            if not _overlap(words, stem_words, length, stem_length):
                continue
            score = _alike(title, stem)
            if score >= TITLE_DOUBT:
                candidates.append(LibraryMatch(index, source.id, "file_name", False, score * 0.9))
    taken_entries: set[int] = set()
    taken_sources: set[str] = set()
    chosen: dict[int, LibraryMatch] = {}
    for match in sorted(candidates, key=lambda m: (m.sure, m.score), reverse=True):
        if match.entry in taken_entries or match.source in taken_sources:
            continue
        taken_entries.add(match.entry)
        taken_sources.add(match.source or "")
        chosen[match.entry] = match
    return [chosen.get(index, LibraryMatch(index, None)) for index in range(len(entries))]
