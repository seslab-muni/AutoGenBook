"""What the resolver reads from a source file: the text of its first and last
pages, its document metadata, DOIs embedded in the PDF's XMP packet, and
title candidates (metadata title and a largest-font heuristic).

Only a few pages are opened, so a 700-page book costs as much as a paper.
Text comes from the KB extractor's own primitives (`engine.retrieval.extract`)
so the resolver sees what the knowledge base sees. A page without a text layer
(a scan) is OCR'd by the KB's own extractor when the caller passes one
(`scans`), through its page cache: the KB build later takes those pages from
there instead of reading them again (issue #401).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from engine.bibliography.identifiers import (
    InvalidIdentifier,
    find_dois,
    fold,
    normalize_doi,
)
from engine.retrieval.extract import (
    OCR_FAILED,
    PDFIUM_LOCK,
    SUPPORTED_EXTS,
    Extractor,
    PdfLine,
    docx_blocks,
    ocr_lines,
    parse_markdown,
    parse_plain_text,
    pptx_blocks,
    textpage_lines,
)

FIRST_PAGES = 6
LAST_PAGES = 2
FIRST_SLIDES = 3
XMP_SCAN_BYTES = 2 << 20  # head and tail of the file searched for an XMP packet

# Why the pages read hold no text, or only a poor reading of a scan (issue #401): `scan` - no text
# layer and no OCR; `ocr-failed` - OCR failed on a page; `ocr-language` - read without a model for
# the book's language. None: the text is the file's own (or a good OCR reading).
Reading = Literal["scan", "ocr-failed", "ocr-language"]


@dataclass
class DocumentText:
    path: Path
    kind: str  # pdf | docx | pptx | md | txt
    page_count: int
    # (page number, text) of the first pages, then of the last pages; slides
    # and DOCX/MD/TXT "pages" are the first blocks of the document.
    pages: list[tuple[int, str]] = field(default_factory=list)
    metadata: dict[str, str] = field(default_factory=dict)  # title, author, subject, keywords
    embedded_dois: list[str] = field(default_factory=list)
    title_candidates: list[str] = field(default_factory=list)
    reading: Reading | None = None
    warnings: list[str] = field(default_factory=list)

    @property
    def first_pages(self) -> list[tuple[int, str]]:
        return [(n, t) for n, t in self.pages if n <= FIRST_PAGES]

    def opening_text(self, limit: int = 4000) -> str:
        """The first pages as one string (for title checks and the LLM)."""
        return "\n\n".join(t for _n, t in self.first_pages)[:limit]

    def front_text(self, pages: int = 2) -> str:
        return "\n\n".join(t for n, t in self.pages if n <= pages)


class UnreadableDocument(ValueError):
    """The file could not be read as a document of its type (corrupt,
    encrypted, truncated): no retry can help."""


def read_document(path: Path, *, scans: Extractor | None = None) -> DocumentText:
    """The text the resolver reads. `scans`: the extractor that OCRs a PDF's pages without a text
    layer (None: such pages read as empty). Raises `UnreadableDocument` when the file cannot be
    read, `ValueError` for an unsupported type."""
    ext = path.suffix.lower()
    if ext not in SUPPORTED_EXTS:
        raise ValueError(f"unsupported file type: {ext or path.name}")
    try:
        return _read_document(path, ext, scans)
    except Exception as exc:  # noqa: BLE001 - pdfium/zip/XML errors all mean "unreadable"
        raise UnreadableDocument(f"{path.name} could not be read ({type(exc).__name__})") from exc


def _read_document(path: Path, ext: str, scans: Extractor | None) -> DocumentText:
    if ext == ".pdf":
        return _read_pdf(path, scans)
    if ext == ".docx":
        return _read_docx(path)
    if ext == ".pptx":
        return _read_pptx(path)
    if ext in {".md", ".txt"}:
        text = path.read_text(encoding="utf-8", errors="replace")
        blocks = parse_markdown(text) if ext == ".md" else parse_plain_text(text)
        doc = DocumentText(path, ext[1:], 1, [(1, "\n".join(b.text for b in blocks[:40]))])
        heading = next((b.text for b in blocks if b.kind == "heading"), "") or (blocks[0].text if blocks else "")
        _add_title(doc, heading)
        return doc
    raise AssertionError(ext)  # pragma: no cover - read_document checked the type


# ------------------------------------------------------------------- PDF
def _read_pdf(path: Path, scans: Extractor | None) -> DocumentText:
    import pypdfium2 as pdfium
    import pypdfium2.raw as pdfium_c

    with PDFIUM_LOCK:
        pdf = pdfium.PdfDocument(str(path))
        try:
            count = len(pdf)
            wanted = list(range(min(count, FIRST_PAGES)))
            wanted += [i for i in range(max(FIRST_PAGES, count - LAST_PAGES), count)]
            page_lines: dict[int, list[PdfLine]] = {}
            for index in wanted:
                page = pdf[index]
                try:
                    _width, height = page.get_size()
                    textpage = page.get_textpage()
                    try:
                        page_lines[index + 1] = textpage_lines(textpage, pdfium_c, height)
                    finally:
                        textpage.close()
                finally:
                    page.close()
            raw_meta = pdf.get_metadata_dict()
        finally:
            pdf.close()
    doc = DocumentText(path, "pdf", count)
    # A scan: most of the pages read have no text layer (a scan may come with a born-digital cover
    # sheet or colophon). A file with a text layer is read as it is, its blank pages (the back of
    # a title page) included; a scan's text-less pages are OCR'd.
    blank = [n - 1 for n, lines in page_lines.items() if not lines]
    if 2 * len(blank) > len(page_lines):
        if scans is None:
            doc.reading = "scan"
        else:
            for index, text in scans.ocr_pages(path, blank, doc.warnings).items():
                page_lines[index + 1] = ocr_lines(text)
            if any(w.startswith(OCR_FAILED) for w in doc.warnings):
                doc.reading = "ocr-failed"
            elif scans.options.ocr_note:
                doc.reading = "ocr-language"
    doc.pages = [(n, "\n".join(line.text for line in lines)) for n, lines in page_lines.items()]
    doc.metadata = {k.lower(): str(v).strip() for k, v in raw_meta.items() if k in {"Title", "Author", "Subject", "Keywords"} and v}
    doc.embedded_dois = _embedded_dois(path, doc.metadata)
    if _plausible_metadata_title(doc.metadata.get("title", ""), path):
        _add_title(doc, doc.metadata["title"])
    for number in (1, 2):
        lines = page_lines.get(number)
        if lines:
            _add_title(doc, title_from_lines(lines))
    return doc


# Every quantifier is bounded and no two adjacent ones can match the same
# characters: the pattern runs over megabytes of raw PDF bytes.
_XMP_DOI = re.compile(
    rb"(?:prism:doi|pdfx:doi|crossmark:DOI|dc:identifier)[ \t\r\n]{0,8}"
    rb"(?:=[ \t]{0,4}[\"']|>(?:[ \t\r\n]{0,16}<rdf:[^<>]{0,200}>){0,3}[ \t\r\n]{0,16})"
    rb"(?:doi:|https?://(?:dx\.)?doi\.org/)?(10\.\d{4,9}/[^\"'<\s]{1,200})",
    re.IGNORECASE,
)


def _embedded_dois(path: Path, metadata: dict[str, str]) -> list[str]:
    """DOIs a publisher put in the XMP packet (uncompressed, as Elsevier,
    Springer, Wiley and most others do) or in the Info dictionary."""
    found: list[str] = []
    try:
        size = path.stat().st_size
        with path.open("rb") as handle:
            chunks = [handle.read(XMP_SCAN_BYTES)]
            if size > 2 * XMP_SCAN_BYTES:
                handle.seek(size - XMP_SCAN_BYTES)
                chunks.append(handle.read())
    except OSError:
        chunks = []
    for chunk in chunks:
        for match in _XMP_DOI.finditer(chunk):
            try:
                doi = normalize_doi(match.group(1).decode("utf-8", errors="ignore"))
            except InvalidIdentifier:
                continue
            if doi not in found:
                found.append(doi)
    for key in ("subject", "keywords", "title"):
        for doi in find_dois(metadata.get(key, "")):
            if doi not in found:
                found.append(doi)
    return found


_JUNK_TITLE = re.compile(
    r"(?i)^(?:\(?microsoft (?:word|powerpoint)|untitled|(?:word |pdf )?document\d*$|slide \d+|title|no title|pii:|doi:|"
    r"layout \d|author guidelines|[a-z]:\\|/|\S+\.(?:docx?|pdf|tex|dvi|pptx?|indd|qxd|rtf)\b)|\d+\.\.\d+\s*$"
)


def _plausible_metadata_title(title: str, path: Path) -> bool:
    title = title.strip()
    if len(title) < 8 or len(title.split()) < 2 or _JUNK_TITLE.search(title):
        return False
    if re.search(r"(?i)\.(docx?|pdf|tex|indd|pptx?)\s*$", title):
        return False
    return fold(re.sub(r"[\W_]+", "", title)) != fold(re.sub(r"[\W_]+", "", path.stem))


_TITLE_NOISE = re.compile(
    r"(?i)^(?:https?://|www\.|doi\b|issn\b|isbn\b|vol(?:ume)?\.?\s*\d|see discussions|downloaded from|"
    r"this article|this content|journal of|proceedings of|copyright|©|arxiv:|published as|\d+\s*$)"
)


def _plausible_title_line(text: str) -> bool:
    words = re.findall(r"[^\W\d_]{2,}", text)
    return len(words) >= 1 and len(text) >= 4 and not _TITLE_NOISE.match(text.strip())


def _size(line: PdfLine) -> float:
    """Effective font size: pdfium reports 1.0 for text drawn through a
    scaled text matrix, where the line's height is the only size there is."""
    return round(line.size if line.size > 1.5 else line.height, 1)


def title_from_lines(lines: list[PdfLine], *, max_chars: int = 300) -> str:
    """The largest-font block of a page: consecutive lines of (about) the
    largest font size among title-like lines, joined. Empty when nothing on
    the page stands out from the body text."""
    usable = [line for line in lines if _plausible_title_line(line.text)]
    if not usable:
        return ""
    sizes = sorted({_size(line) for line in usable}, reverse=True)
    all_sizes = sorted(_size(line) for line in lines)
    body = all_sizes[len(all_sizes) // 2]
    for size in sizes[:3]:
        if size < body * 1.15:
            break
        tolerance = max(0.6, 0.06 * size)
        block: list[PdfLine] = []
        for line in lines:
            if abs(_size(line) - size) <= tolerance and _plausible_title_line(line.text):
                if block and line.top - block[-1].bottom > 1.8 * max(block[-1].height, line.height):
                    break
                block.append(line)
            elif block:
                break
        text = re.sub(r"\s+", " ", " ".join(line.text for line in block)).replace("\ufffe", "").strip()
        if len(re.findall(r"[^\W\d_]{2,}", text)) >= 2 and 8 <= len(text) <= max_chars:
            return text
    return ""


def clean_title(text: str) -> str:
    """A title candidate as a search query, or "" when it cannot be one.

    Small caps typeset as a capital plus a smaller-font rest come out as
    "S ERVICE I NNOVATION"; they are joined back. Letter-spaced text
    ("I n t e r n a t i o n a l"), text that starts in lower case (body text
    in a large font, a drop cap's remainder) and paragraph-length text are
    rejected: a garbled query only costs a request and finds nothing."""
    title = re.sub(r"\s+", " ", (text or "").replace("\ufffe", "")).strip(" .:;-*\u2217")
    title = re.sub(r"\b([A-Z]) (?=[A-Z]{2,}\b)", r"\1", title)
    tokens = title.split()
    drop_cap = re.match(r"[A-Z] [a-z]", title)
    if len(title) < 8 or len(tokens) > 30 or drop_cap or not (title[:1].isupper() or title[:1].isdigit()):
        return ""
    single = sum(1 for t in tokens if len(t) == 1 and t.isalpha() and t not in {"A", "a", "I"})
    if single / len(tokens) > 0.25:
        return ""
    return title


def _add_title(doc: DocumentText, title: str) -> None:
    title = clean_title(title)
    if title and all(fold(title) != fold(t) for t in doc.title_candidates):
        doc.title_candidates.append(title)


# ------------------------------------------------------------ DOCX / PPTX
def _core_properties(obj: object) -> dict[str, str]:
    props = getattr(obj, "core_properties", None)
    out: dict[str, str] = {}
    for key, attr in (("title", "title"), ("author", "author"), ("subject", "subject"), ("keywords", "keywords")):
        value = getattr(props, attr, None) if props is not None else None
        if value and str(value).strip():
            out[key] = str(value).strip()
    return out


def _read_docx(path: Path) -> DocumentText:
    from docx import Document

    blocks = docx_blocks(path)
    doc = DocumentText(path, "docx", 1, [(1, "\n".join(b.text for b in blocks[:60]))])
    doc.metadata = _core_properties(Document(str(path)))
    if _plausible_metadata_title(doc.metadata.get("title", ""), path):
        _add_title(doc, doc.metadata["title"])
    _add_title(doc, next((b.text for b in blocks if b.kind == "heading"), ""))
    doc.embedded_dois = find_dois(" ".join(doc.metadata.values()))
    return doc


def _read_pptx(path: Path) -> DocumentText:
    from pptx import Presentation

    blocks = pptx_blocks(path)
    slides = sorted({b.slide for b in blocks if b.slide is not None})
    count = len(slides)
    wanted = slides[:FIRST_SLIDES] + [s for s in slides[-LAST_PAGES:] if s not in slides[:FIRST_SLIDES]]
    doc = DocumentText(path, "pptx", count)
    for number in wanted:
        doc.pages.append((number, "\n".join(b.text for b in blocks if b.slide == number)))
    doc.metadata = _core_properties(Presentation(str(path)))
    if _plausible_metadata_title(doc.metadata.get("title", ""), path):
        _add_title(doc, doc.metadata["title"])
    first = [b for b in blocks if b.slide == (slides[0] if slides else None)]
    if first and not re.fullmatch(r"Slide \d+", first[0].text):
        _add_title(doc, first[0].text)
    return doc
