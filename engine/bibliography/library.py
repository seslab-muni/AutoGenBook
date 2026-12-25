"""A person's reference library (a Zotero, Citavi, EndNote or Mendeley export) read into CSL-JSON
records, and each record matched to the sources a project already has.

    from engine.bibliography.library import parse_library, match_library, SourceRef

    library = parse_library(text, file_name="moje.bib")          # -> Library (format, entries)
    matches = match_library(library.entries, [SourceRef(id, record_or_none, file_name), ...])

**Formats**: BibTeX (`.bib`), CSL-JSON (`.json`: a list of items, or `{"items": [...]}`) and RIS
(`.ris`, `.txt`), told apart by the file name and then by the content. No account, no network.

**Matching**, one source per entry at most and one entry per source:

1. an identifier both name (DOI, ISBN) - `sure`;
2. the title (at least `TITLE_SURE` alike, folded and without punctuation) with the same year, or
   no year on either side - `sure`; the title alike but a year missing on one side or different, or the title only
   `TITLE_DOUBT` alike - not sure (the author confirms);
3. a source without a record: the entry's title against the file's name - never sure.

The best-scoring pairs are taken first, identifiers before titles.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Mapping, Sequence

from engine.bibliography.bibtex import parse_bibtex
from engine.bibliography.csl import (
    clean_text,
    compact_title,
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


class UnreadableLibrary(ValueError):
    """The text is none of the formats, or is over the limits."""


@dataclass(frozen=True)
class Library:
    format: Format
    entries: list[dict[str, Any]]
    """Normalised CSL items with a title; each `id` is the export's key (or `entry-<n>`)."""
    skipped: int
    """Entries the export had that carry no title (nothing to cite)."""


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
    if fmt == "bibtex":
        raw = parse_bibtex(text, max_chars=MAX_LIBRARY_BYTES)
        total = len(re.findall(r"(?m)^\s*@(?!string|comment|preamble)[A-Za-z]+\s*[{(]", text, re.IGNORECASE))
    elif fmt == "ris":
        raw = parse_ris(text)
        total = len(re.findall(r"(?m)^TY  - ", text))
    else:
        raw = _csl_items(text)
        total = len(raw)
    if len(raw) > MAX_LIBRARY_ENTRIES:
        raise UnreadableLibrary(f"more than {MAX_LIBRARY_ENTRIES} entries")
    entries = []
    for index, item in enumerate(raw):
        key = str(item.get("id") or "").strip() or f"entry-{index + 1}"
        record = normalize_item(item, id=key)
        if record.get("title"):
            entries.append(record)
    if not entries and total == 0:
        raise UnreadableLibrary("no entries found")
    return Library(format=fmt, entries=entries, skipped=max(0, total - len(entries)))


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


def _words(text: str) -> set[str]:
    """A title's folded words of four letters or more: a cheap overlap check before the costly
    comparison."""
    return set(re.findall(r"\w{4,}", fold(clean_text(text)).lower()))


def _alike(a: str, b: Mapping[str, Any]) -> float:
    return max(title_similarity(a, b), title_similarity(str(b.get("title") or ""), {"title": a}))


def match_library(entries: Sequence[Mapping[str, Any]], sources: Sequence[SourceRef]) -> list[LibraryMatch]:
    """One `LibraryMatch` per entry, in entry order (`source` None: no source is it)."""
    candidates: list[LibraryMatch] = []
    by_doi = {d: s.id for s in sources if s.record and (d := _doi(s.record))}
    by_isbn = {i: s.id for s in sources if s.record and (i := _isbn(s.record))}
    titled = [(s, _words(str(s.record.get("title") or "")), item_year(s.record)) for s in sources if s.record and s.record.get("title")]
    bare = [(s, readable_stem(s.file_name)) for s in sources if not (s.record and s.record.get("title"))]
    for index, entry in enumerate(entries):
        doi, isbn = _doi(entry), _isbn(entry)
        if doi and doi in by_doi:
            candidates.append(LibraryMatch(index, by_doi[doi], "doi", True, 2.0))
            continue
        if isbn and isbn in by_isbn:
            candidates.append(LibraryMatch(index, by_isbn[isbn], "isbn", True, 2.0))
            continue
        title = str(entry.get("title") or "")
        if not compact_title(title):
            continue
        words, year = _words(title), item_year(entry)
        for source, source_words, source_year in titled:
            if words and source_words and len(words & source_words) < 0.5 * min(len(words), len(source_words)):
                continue
            score = _alike(title, source.record or {})
            if score >= TITLE_SURE:
                # The same year, or neither has one: sure. One without a year, or another year: not.
                candidates.append(LibraryMatch(index, source.id, "title", year == source_year, score))
            elif score >= TITLE_DOUBT:
                candidates.append(LibraryMatch(index, source.id, "title", False, score))
        for source, stem in bare:
            score = _alike(title, {"title": stem})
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
