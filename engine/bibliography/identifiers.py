"""Identifier extraction and validation: DOI, ISBN-10/13 and arXiv ids.

Every identifier that leaves this module is in a canonical, validated form
(`normalize_doi`, `normalize_isbn`, `normalize_arxiv`), so nothing a document
contains can reach a lookup URL unchecked. The normalisers raise
`InvalidIdentifier` (a `ValueError`) for anything that does not pass; the
`find_*` scanners silently skip such candidates.

Where an identifier is looked for matters as much as how: a paper's first
page carries its own DOI and arXiv stamp, while its reference list carries
everybody else's; a book carries its own ISBN on the copyright page (one of
the first pages) or the back cover (the last page). The scanners take the
text of the pages they should look at and stop at a references heading.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from urllib.parse import unquote


class InvalidIdentifier(ValueError):
    """A DOI, ISBN or arXiv id that fails validation."""


# ------------------------------------------------------------------- DOI
# Crossref's recommended pattern for modern DOIs plus the `<>[]+` that
# SICI-era DOIs use. Quotes, braces, backslashes and whitespace never belong
# to a DOI we accept (the lookup URL quotes everything but `/` anyway).
_DOI_VALID = re.compile(r"^10\.\d{4,9}/[-._;()/:a-z0-9<>\[\]+]+$")
_DOI_SCAN = re.compile(r"10\.\d{4,9}/[^\s\"'{}|\\^`]+", re.IGNORECASE)
_DOI_PREFIX = re.compile(r"(?i)^(?:doi:\s*|https?://(?:dx\.)?doi\.org/|(?:dx\.)?doi\.org/)")
_DOI_TRAILING = ".,;:'\"”’»"
_DOI_MAX_LEN = 200


def normalize_doi(value: str) -> str:
    """Canonical DOI: prefix (`doi:`, `https://doi.org/`) removed, URL-decoded,
    trailing sentence punctuation and unbalanced closing brackets stripped,
    lower-cased (DOIs are case-insensitive). Raises `InvalidIdentifier`."""
    text = unquote((value or "").strip())
    text = _DOI_PREFIX.sub("", text).strip()
    text = _strip_doi_tail(text).lower()
    if len(text) > _DOI_MAX_LEN or not _DOI_VALID.match(text):
        raise InvalidIdentifier(f"not a DOI: {value[:80]!r}")
    return text


def _strip_doi_tail(text: str) -> str:
    while text:
        last = text[-1]
        if last in _DOI_TRAILING:
            text = text[:-1]
        elif last == ")" and text.count("(") < text.count(")"):
            text = text[:-1]
        elif last == "]" and text.count("[") < text.count("]"):
            text = text[:-1]
        else:
            break
    return text


def find_dois(text: str) -> list[str]:
    """Valid DOIs in `text`, in order of appearance, without duplicates.

    A DOI broken across a line (`10.1016/j.indmarman.` + newline +
    `2013.05.007`) is offered both joined and as printed; the lookup decides
    which one exists."""
    found: list[str] = []
    for match in _DOI_SCAN.finditer(text or ""):
        raw = match.group(0)
        candidates = [raw]
        rest = text[match.end():]
        # Continuations start with a digit or a lower-case letter; a capital
        # starts the next sentence or heading.
        cont = re.match(r"[ \t]*\n[ \t]*([0-9a-z][^\s\"'<>{}|\\^`]*)", rest)
        if cont and raw[-1:] in "./-_":
            joined = raw + cont.group(1)
            # after a separator the printed form cannot be complete; after a
            # full stop it usually is (the end of a sentence)
            candidates = [joined, raw] if raw[-1:] in "/-_" else [raw, joined]
        for candidate in candidates:
            try:
                doi = normalize_doi(candidate)
            except InvalidIdentifier:
                continue
            if doi not in found:
                found.append(doi)
    return found


# ------------------------------------------------------------------ ISBN
_HYPHENS = "-‐‑‒–—− "
_ISBN_LABELLED = re.compile(
    r"(?i)\bISBN(?:[-\s]?1[03])?(?:\s*\([^)]{0,30}\))?\s*[:#]?\s*((?:97[89][" + _HYPHENS + r"]?)?(?:\d[" + _HYPHENS + r"]?){8}\d[" + _HYPHENS + r"]?[\dX])(?![\dX])"
)
_ISBN_BARE13 = re.compile(r"(?<![\d-])(97[89](?:[" + _HYPHENS + r"]?\d){10})(?![\d])")


def _isbn10_ok(digits: str) -> bool:
    if not re.fullmatch(r"\d{9}[\dX]", digits):
        return False
    total = sum((10 - i) * (10 if c == "X" else int(c)) for i, c in enumerate(digits))
    return total % 11 == 0


def _isbn13_ok(digits: str) -> bool:
    if not re.fullmatch(r"97[89]\d{10}", digits):
        return False
    total = sum((1 if i % 2 == 0 else 3) * int(c) for i, c in enumerate(digits))
    return total % 10 == 0


def isbn10_to_13(isbn10: str) -> str:
    body = "978" + isbn10[:9]
    check = (10 - sum((1 if i % 2 == 0 else 3) * int(c) for i, c in enumerate(body)) % 10) % 10
    return body + str(check)


def normalize_isbn(value: str) -> str:
    """Canonical ISBN-13 (digits only) from an ISBN-10 or -13 in any
    hyphenation; the checksum must hold. Raises `InvalidIdentifier`."""
    text = re.sub(r"(?i)^isbn(?:-?1[03])?:?", "", (value or "").strip())
    digits = re.sub(r"[" + _HYPHENS + r"]", "", text).upper()
    if _isbn13_ok(digits):
        return digits
    if _isbn10_ok(digits):
        return isbn10_to_13(digits)
    raise InvalidIdentifier(f"not an ISBN: {value[:40]!r}")


@dataclass(frozen=True)
class IsbnHit:
    isbn: str  # ISBN-13
    page: int  # 1-based page (negative: counted from the end, -1 = last page)
    labelled: bool  # preceded by "ISBN"
    copyright_context: bool  # on a page that reads like a copyright/imprint page


_COPYRIGHT_HINTS = re.compile(
    r"(?i)(©|\(c\)\s*\d{4}|copyright|all rights reserved|library of congress|british library|cataloging|"
    r"cataloguing|printed in|first published|published by|e-?book isbn|isbn \(print|isbn \(pdf|isbn \(e)"
)


def find_isbns(pages: list[tuple[int, str]]) -> list[IsbnHit]:
    """ISBNs on the given `(page number, text)` pages, best candidate first:
    copyright-page context, then labelled `ISBN`, then earlier pages."""
    hits: dict[str, IsbnHit] = {}
    for page, text in pages:
        body = cut_at_references(text)
        copyright_context = bool(_COPYRIGHT_HINTS.search(body))
        spans: list[tuple[str, bool]] = [(m.group(1), True) for m in _ISBN_LABELLED.finditer(body)]
        spans += [(m.group(1), False) for m in _ISBN_BARE13.finditer(body)]
        for raw, labelled in spans:
            try:
                isbn = normalize_isbn(raw)
            except InvalidIdentifier:
                continue
            hit = IsbnHit(isbn, page, labelled, copyright_context)
            previous = hits.get(isbn)
            if previous is None or _isbn_rank(hit) < _isbn_rank(previous):
                hits[isbn] = hit
    return sorted(hits.values(), key=_isbn_rank)


def _isbn_rank(hit: IsbnHit) -> tuple[int, int, int]:
    position = hit.page if hit.page > 0 else 1000 - hit.page
    return (0 if hit.copyright_context else 1, 0 if hit.labelled else 1, position)


# ----------------------------------------------------------------- arXiv
_ARXIV_NEW = r"(\d{2})(\d{2})\.(\d{4,5})"
_ARXIV_OLD = r"([a-z]+(?:-[a-z]+)?(?:\.[A-Z]{2})?)/(\d{2})(\d{2})(\d{3})"
_ARXIV_SCAN = re.compile(
    r"(?i)(?:arxiv\s*:\s*|arxiv\.org/(?:abs|pdf)/)(" + _ARXIV_NEW + r"|" + _ARXIV_OLD + r")(v\d+)?"
)


def normalize_arxiv(value: str) -> str:
    """Canonical arXiv id without version: `2210.03629` or `hep-th/9901001`.
    Accepts `arXiv:` and arxiv.org URL forms. Raises `InvalidIdentifier`."""
    text = (value or "").strip()
    text = re.sub(r"(?i)^(?:arxiv\s*:\s*|https?://(?:export\.)?arxiv\.org/(?:abs|pdf)/)", "", text)
    text = re.sub(r"(?i)(?:v\d+)?(?:\.pdf)?$", "", text)
    new = re.fullmatch(_ARXIV_NEW, text)
    # 4-digit numbers from 0704 (April 2007), 5-digit ones from 1501.
    if new and 1 <= int(new.group(2)) <= 12 and int(new.group(1)) >= 7 and (len(new.group(3)) == 4 or int(new.group(1)) >= 15):
        return text
    old = re.fullmatch(_ARXIV_OLD, text)
    if old and 1 <= int(old.group(3)) <= 12:
        return text
    raise InvalidIdentifier(f"not an arXiv id: {value[:40]!r}")


def find_arxiv_ids(text: str) -> list[str]:
    found: list[str] = []
    for match in _ARXIV_SCAN.finditer(cut_at_references(text or "")):
        try:
            arxiv = normalize_arxiv(match.group(1))
        except InvalidIdentifier:
            continue
        if arxiv not in found:
            found.append(arxiv)
    return found


# ------------------------------------------------------------- helpers
_REFERENCES_HEADING = re.compile(
    r"(?im)^[ \t]*(?:\d+\.?[ \t]*)?(?:references|bibliography|works cited|literature cited|literatura|"
    r"seznam literatury|reference list|sources)[ \t]*$"
)


def cut_at_references(text: str) -> str:
    """`text` up to a references/bibliography heading on its own line."""
    match = _REFERENCES_HEADING.search(text or "")
    return text[: match.start()] if match else (text or "")


def fold(text: str) -> str:
    """Lower-case ASCII folding (accents removed) for matching names and titles."""
    decomposed = unicodedata.normalize("NFKD", text or "")
    return "".join(c for c in decomposed if not unicodedata.combining(c)).casefold()
