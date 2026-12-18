"""Tolerant outline import (issue #185): pasted text or a dropped file -> a
`DraftNode` tree, deterministically and without an LLM.

Every format is first turned into text lines that carry their structure as
plain markers (`#` headings, indented `- ` items), then one line parser
builds the tree:

- Markdown headings, numbering (`1.`, `1.2`, `2.3.1)`, `IV.`, `b)`), keyword
  numbering (`Chapter 3:`, `Week 4 -`, `Týden 2`, `Přednáška 5`), bullets and
  indentation all nest. Siblings are found by marker style: an item is the
  sibling of the nearest open item with the same marker at the same
  indentation, and a child of the item above it otherwise (so `1.` / `a)` /
  `2.` nests correctly even without indentation).
- Headings win over lists: when a document has at least two headings, the
  headings are the outline and everything under one (lists, prose) becomes
  its summary - the shape `api/application/book_spec.py:SpecRenderer` writes,
  so an exported spec re-imports unchanged. A single top heading that is the
  first one (a document title) is dropped.
- Without headings, list items are the outline and prose is their summary;
  with no markers at all, short title-like lines are the outline.
- `(12 pages)` / `(12 p.)` / `- 12 pages` hints become page budgets;
  `Chapter 1:` / `Week 3 -` / numbering prefixes are stripped from titles.
- Items below `max_depth` fold into their ancestor's summary (`depth_clamped`).

Files: DOCX (heading styles, list levels, schedule tables), PDF (headings by
font size, indentation by left offset), PPTX (slide titles, bullet levels),
Markdown/TXT, and JSON (`book_structure.json`'s `childs` or any nested
`title`/`children` shape).
"""

from __future__ import annotations

import json
import re
import statistics
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from engine.assemble.markdown import strip_writing_instructions
from engine.errors import InputError
from engine.outline.model import MAX_NODES, MAX_TITLE_CHARS, DraftNode, count, walk
from engine.spec.book_txt import normalize_outline_title, summarize_body

# A pasted or extracted outline is cut here; nothing longer is a syllabus.
MAX_LINES = 20_000
SUPPORTED_EXTS = (".txt", ".md", ".markdown", ".docx", ".pdf", ".pptx", ".json")

Warning = Literal["depth_clamped", "truncated", "empty"]


class OutlineParseError(InputError):
    """The input cannot be read as an outline (unsupported or corrupt file)."""


@dataclass
class ParseResult:
    nodes: list[DraftNode]
    warnings: list[Warning] = field(default_factory=list)


# ----------------------------------------------------------------- markers
_TAB_WIDTH = 4
# Every pattern below runs on one whitespace-collapsed, length-capped line and
# has no nested or adjacent unbounded quantifiers, so matching stays linear.
_MAX_LINE_CHARS = 1000
_HEADING_RE = re.compile(r"^(#{1,6}) (.*)$")
_TRAILING_HASHES_RE = re.compile(r" #+$")
_BOLD_LINE_RE = re.compile(r"^(?:\*\*(?P<a>[^*]+)\*\*|__(?P<b>[^_]+)__):?$")
_BULLET_RE = re.compile(r"^(?:[-*+•‣◦▪▫·–—])\s+(?:\[[ xX]\]\s+)?(?P<rest>.+)$")
_NUMBER_RE = re.compile(r"^(?P<num>\d{1,3}(?:\.\d{1,3})*)(?P<sep>[.):]?)\s+(?P<rest>.+)$")
_ROMAN_RE = re.compile(r"^(?P<num>[IVXLC]{1,6})[.)]\s+(?P<rest>.+)$")
_ALPHA_RE = re.compile(r"^(?P<num>[A-Za-z])[.)]\s+(?P<rest>.+)$")
# Keyword numbering by rank: a "Part" holds chapters, a chapter-like unit
# (chapter, week, lecture, ... in English and Czech) holds sections. Units of
# one rank are siblings whatever word they use.
_KEYWORD_RANKS = {
    0: ("part", "část", "cast", "blok", "oddíl", "oddil"),
    1: (
        "chapter", "unit", "module", "week", "lecture", "lesson", "session", "topic", "kapitola", "téma", "tema",
        "týden", "tyden", "přednáška", "prednaska", "lekce", "seminář", "seminar", "cvičení", "cviceni", "modul",
    ),
    2: ("section", "sekce"),
}
_KEYWORD_RANK = {word: rank for rank, words in _KEYWORD_RANKS.items() for word in words}
_KEYWORDS = tuple(sorted(_KEYWORD_RANK, key=len, reverse=True))
_KEYWORD_RE = re.compile(
    r"^(?P<kw>" + "|".join(_KEYWORDS) + r")\s+(?P<num>\d{1,3}|[IVXLC]{1,6})\b\s*[:.)\-–—]?\s*(?P<rest>.*)$",
    re.IGNORECASE,
)
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]*\)")
_EXTRA_PAGE_HINT_RE = re.compile(
    r"(?:\(\s*(?P<a>\d+(?:[.,]\d+)?)\s*(?:pp?\.|str\.)\s*\)|[,\-–—]\s*(?P<b>\d+(?:[.,]\d+)?)\s*(?:pages?|pp?\.|stran|strany|str\.))\s*$",
    re.IGNORECASE,
)
# A plain line like "Literature:" or "Zdroje" opens a reading list: the items
# indented below it are references, not outline nodes.
_REFERENCES_LABEL_RE = re.compile(
    r"^[*_`\s]*(?:sources?|references?|literature|reading(?:s| list)?|bibliography|zdroje|odkazy|literatura|"
    r"doporu[čc]en[áa] literatura|studijn[íi] literatura)\b[^:]{0,40}:?[*_`\s]*$",
    re.IGNORECASE,
)
_TITLE_LIKE_MAX_CHARS = 120
_TITLE_LIKE_MAX_WORDS = 16


@dataclass
class _Line:
    """One input line: `kind` is heading, item (a list marker) or plain;
    `style` identifies the marker for sibling detection."""

    raw: str
    text: str
    indent: int
    kind: Literal["heading", "item", "plain"]
    style: tuple[Any, ...] = ()


def _indent_of(line: str) -> int:
    expanded = line[: _MAX_LINE_CHARS * 2].expandtabs(_TAB_WIDTH)
    return min(len(expanded) - len(expanded.lstrip(" ")), _MAX_LINE_CHARS)


def _classify(raw: str) -> _Line | None:
    stripped = " ".join(raw.split())[:_MAX_LINE_CHARS]
    if not stripped:
        return None
    indent = _indent_of(raw)
    raw = " " * indent + stripped
    if heading := _HEADING_RE.match(stripped):
        title = _TRAILING_HASHES_RE.sub("", heading.group(2)).strip()
        return _Line(raw, title, 0, "heading", ("h", len(heading.group(1))))
    if bold := _BOLD_LINE_RE.match(stripped):
        return _Line(raw, bold.group("a") or bold.group("b") or "", indent, "item", ("bold",))
    if keyword := _KEYWORD_RE.match(stripped):
        rest = keyword.group("rest").strip()
        text = rest or f"{keyword.group('kw')} {keyword.group('num')}"
        return _Line(raw, text, indent, "item", ("kw", _KEYWORD_RANK[keyword.group("kw").casefold()]))
    if number := _NUMBER_RE.match(stripped):
        segments = number.group("num").split(".")
        rest = number.group("rest")
        # "1 Introduction" (no separator) counts only for short numbers before a
        # word, so "2020 results" or "3 x 4" stay prose.
        if number.group("sep") or len(segments) > 1 or (len(segments[0]) <= 2 and rest[:1].isupper()):
            return _Line(raw, rest, indent, "item", ("num", len(segments)))
    if roman := _ROMAN_RE.match(stripped):
        return _Line(raw, roman.group("rest"), indent, "item", ("roman",))
    if alpha := _ALPHA_RE.match(stripped):
        return _Line(raw, alpha.group("rest"), indent, "item", ("alpha", alpha.group("num").isupper()))
    if bullet := _BULLET_RE.match(stripped):
        return _Line(raw, bullet.group("rest"), indent, "item", ("bullet",))
    return _Line(raw, stripped, indent, "plain", ("plain",))


def clean_title(raw: str) -> tuple[str, float | None]:
    """Title text without markup, numbering, keyword prefix or page hint,
    plus the page hint if there was one."""
    text = _MD_LINK_RE.sub(r"\1", raw).strip()
    pages: float | None = None
    if extra := _EXTRA_PAGE_HINT_RE.search(text):
        pages = float((extra.group("a") or extra.group("b")).replace(",", "."))
        text = text[: extra.start()].rstrip()
    title, hinted = normalize_outline_title(text)
    if hinted is not None:
        pages = hinted
    if keyword := _KEYWORD_RE.match(title):
        title = keyword.group("rest").strip() or title
    title = re.sub(r"\s+", " ", title).strip(" \t:|-–—")
    return title[:MAX_TITLE_CHARS].rstrip(), pages


def _title_like(text: str) -> bool:
    return (
        len(text) <= _TITLE_LIKE_MAX_CHARS
        and len(text.split()) <= _TITLE_LIKE_MAX_WORDS
        and not text.rstrip().endswith((".", ",", ";"))
    )


@dataclass
class _Open:
    line: _Line
    node: DraftNode
    body: list[str]


def _structural_mode(lines: list[_Line]) -> tuple[str, set[int]]:
    """Which lines carry the outline: `headings`, `items` or `plain`, and the
    indexes of headings dropped as a document title."""
    heading_idx = [i for i, line in enumerate(lines) if line.kind == "heading"]
    dropped: set[int] = set()
    if heading_idx:
        top = min(lines[i].style[1] for i in heading_idx)
        tops = [i for i in heading_idx if lines[i].style[1] == top]
        if len(tops) == 1 and tops[0] == heading_idx[0] and len(heading_idx) > 1:
            dropped.add(tops[0])
    remaining = [i for i in heading_idx if i not in dropped]
    if len(remaining) >= 2:
        return "headings", dropped
    if any(line.kind == "item" for line in lines):
        return "items", dropped | set(remaining)
    if remaining:
        return "headings", dropped
    return "plain", dropped


def _build(lines: list[_Line], max_depth: int) -> ParseResult:
    limit = max(1, int(max_depth))
    folded = False
    mode, dropped = _structural_mode(lines)
    roots: list[DraftNode] = []
    stack: list[_Open] = []
    opened: list[_Open] = []

    def structural(index: int, line: _Line) -> bool:
        if index in dropped:
            return False
        if mode == "headings":
            return line.kind == "heading"
        if mode == "items":
            return line.kind == "item"
        return line.kind == "plain" and _title_like(line.text)

    references_indent: int | None = None
    for index, line in enumerate(lines):
        if references_indent is not None and line.indent <= references_indent and line.kind != "plain":
            references_indent = None
        if line.kind == "plain" and _REFERENCES_LABEL_RE.match(line.text):
            references_indent = line.indent
        if references_indent is not None or not structural(index, line):
            if stack and index not in dropped:
                stack[-1].body.append(line.raw.strip())
            continue
        title, pages = clean_title(line.text)
        if not title:
            continue
        if mode == "headings":
            while stack and stack[-1].line.style[1] >= line.style[1]:
                stack.pop()
        else:
            while stack and stack[-1].line.indent > line.indent:
                stack.pop()
            for position in range(len(stack) - 1, -1, -1):
                candidate = stack[position].line
                if candidate.indent < line.indent:
                    break
                if candidate.style == line.style:
                    del stack[position:]
                    break
        if len(stack) >= limit:
            # Deeper than the outline may go: the item becomes a line of the
            # brief of its ancestor at the deepest level, so the tree never
            # nests deeper than `max_depth` (and recursion over it stays shallow).
            stack[-1].body.append(f"- {title}")
            folded = True
            continue
        node = DraftNode(title=title, n_pages=pages)
        (stack[-1].node.children if stack else roots).append(node)
        entry = _Open(line, node, [])
        stack.append(entry)
        opened.append(entry)

    for entry in opened:
        entry.node.summary = summarize_body(entry.body)
    result = finalize(roots, max_depth)
    if folded and "depth_clamped" not in result.warnings:
        result.warnings.insert(0, "depth_clamped")
    return result


def finalize(nodes: list[DraftNode], max_depth: int) -> ParseResult:
    """Clamp to `max_depth` (deeper titles fold into the ancestor's summary)
    and to `MAX_NODES`, and report what was changed."""
    warnings: list[Warning] = []
    limit = max(1, int(max_depth))

    def clamp(items: list[DraftNode], depth: int) -> None:
        for node in items:
            if depth == limit and node.children:
                folded = "\n".join(f"- {child.title}" for child in walk(node.children))
                node.summary = f"{node.summary}\n{folded}".strip() if node.summary else folded
                node.children = []
                if "depth_clamped" not in warnings:
                    warnings.append("depth_clamped")
            clamp(node.children, depth + 1)

    clamp(nodes, 1)
    if count(nodes) > MAX_NODES:
        budget = [MAX_NODES]

        def prune(items: list[DraftNode]) -> list[DraftNode]:
            kept: list[DraftNode] = []
            for node in items:
                if budget[0] <= 0:
                    break
                budget[0] -= 1
                node.children = prune(node.children)
                kept.append(node)
            return kept

        nodes = prune(nodes)
        warnings.append("truncated")
    if not nodes:
        warnings.append("empty")
    return ParseResult(nodes=nodes, warnings=warnings)


def parse_text(text: str, max_depth: int = 5) -> ParseResult:
    """Parse pasted or typed text (any mix of headings, numbering, bullets)."""
    lines = [line for raw in str(text or "").splitlines()[:MAX_LINES] if (line := _classify(raw)) is not None]
    return _build(lines, max_depth)


# ------------------------------------------------------------------- files
def parse_file(path: Path, max_depth: int = 5, *, ext: str | None = None) -> ParseResult:
    """Parse an outline file; `ext` overrides the suffix of `path` (for
    uploads stored under an opaque name). Raises `OutlineParseError`."""
    suffix = (ext or path.suffix).lower()
    if suffix not in SUPPORTED_EXTS:
        raise OutlineParseError(f"unsupported outline file type {suffix or '(none)'}")
    try:
        if suffix == ".json":
            return _parse_json(path.read_text(encoding="utf-8-sig"), max_depth)
        if suffix in {".txt", ".md", ".markdown"}:
            text = path.read_text(encoding="utf-8-sig", errors="replace")
        elif suffix == ".docx":
            text = "\n".join(_docx_lines(path))
        elif suffix == ".pptx":
            text = "\n".join(_pptx_lines(path))
        else:
            text = "\n".join(_pdf_lines(path))
        return parse_text(text, max_depth)
    except OutlineParseError:
        raise
    except Exception as exc:  # noqa: BLE001 - any reader failure means "not readable"
        raise OutlineParseError(f"cannot read the {suffix[1:].upper()} file: {exc}") from exc


def _docx_list_level(paragraph: Any, style: str) -> int | None:
    p_pr = paragraph._p.pPr  # noqa: SLF001 - python-docx exposes numbering only on the XML
    num_pr = p_pr.numPr if p_pr is not None else None
    if num_pr is not None:
        ilvl = num_pr.ilvl
        return int(ilvl.val) if ilvl is not None and ilvl.val is not None else 0
    if match := re.match(r"(?i)list(?:\s+\w+)?\s*(\d)?$", style.strip()):
        return int(match.group(1)) - 1 if match.group(1) else 0
    return None


def _docx_lines(path: Path) -> list[str]:
    from docx import Document
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    document = Document(str(path))
    out: list[str] = []
    for element in document.element.body.iterchildren():
        tag = element.tag.rsplit("}", 1)[-1]
        if tag == "tbl":
            table = Table(element, document)
            out.extend(table_lines([[cell.text for cell in row.cells] for row in table.rows]))
            continue
        if tag != "p":
            continue
        paragraph = Paragraph(element, document)
        text = " ".join(paragraph.text.split())
        if not text:
            continue
        style = (paragraph.style.name if paragraph.style is not None else "") or ""
        if heading := re.match(r"(?i)heading\s*(\d)", style):
            out.append("#" * min(6, int(heading.group(1)) + 1) + " " + text)
        elif style.strip().lower() == "title":
            out.append("# " + text)
        elif (level := _docx_list_level(paragraph, style)) is not None:
            out.append("  " * max(0, level) + "- " + text)
        else:
            out.append(text)
    return out


_TOPIC_HEADER_RE = re.compile(
    r"topic|title|subject|content|lecture|theme|t[ée]ma|n[áa]zev|obsah|p[řr]edn[áa][šs]ka|n[áa]pl[ňn]",
    re.IGNORECASE,
)
_NUMERIC_CELL_RE = re.compile(r"^[\d\s.,:/\-–—()]+$")


def table_lines(rows: list[list[str]]) -> list[str]:
    """A schedule table (Week | Topic | Reading) as outline items: one item
    per row from the topic column, the row's other text cells as its body."""
    cleaned = [[" ".join(str(cell).split()) for cell in row] for row in rows]
    cleaned = [row for row in cleaned if any(row)]
    if len(cleaned) < 2:
        return []
    width = max(len(row) for row in cleaned)
    header, data = cleaned[0], cleaned[1:]
    column = next((i for i, cell in enumerate(header) if _TOPIC_HEADER_RE.search(cell)), None)
    if column is None:
        best = -1.0
        for i in range(width):
            values = [row[i] for row in data if i < len(row) and row[i]]
            if not values or all(_NUMERIC_CELL_RE.match(v) for v in values):
                continue
            average = statistics.mean(len(v) for v in values)
            if average <= 150 and average > best:
                best, column = average, i
    if column is None:
        return []
    out: list[str] = []
    for row in data:
        title = row[column] if column < len(row) else ""
        if not title:
            continue
        out.append("- " + title)
        for i, cell in enumerate(row):
            if i != column and len(cell) >= 12 and not _NUMERIC_CELL_RE.match(cell):
                out.append("  > " + cell)  # a quote marker keeps a cell like "Chapter 3 ..." prose
    return out


def _pptx_lines(path: Path) -> list[str]:
    from pptx import Presentation

    out: list[str] = []
    for slide in Presentation(str(path)).slides:
        title_shape = slide.shapes.title
        title_id = title_shape.shape_id if title_shape is not None else None
        title = " ".join((title_shape.text or "").split()) if title_shape is not None else ""
        if title:
            out.append("# " + title)
        for shape in slide.shapes:
            if shape.shape_id == title_id or not getattr(shape, "has_text_frame", False):
                continue
            for paragraph in shape.text_frame.paragraphs:
                text = " ".join(paragraph.text.split())
                if text:
                    out.append("  " * int(paragraph.level or 0) + "- " + text)
    return out


def _pdf_lines(path: Path) -> list[str]:
    from engine.retrieval.extract import ExtractOptions, Extractor

    pages = Extractor(ExtractOptions()).pdf_lines(path)
    lines = [line for page in pages for line in page if line.text.strip()]
    if not lines:
        return []
    weight: Counter[float] = Counter()
    for line in lines:
        weight[round(line.size, 1)] += len(line.text)
    body = weight.most_common(1)[0][0] or 10.0
    heading_sizes = sorted({s for s in weight if s >= body * 1.15}, reverse=True)
    level_of = {size: min(4, rank + 1) for rank, size in enumerate(heading_sizes)}
    margins: dict[int, float] = {}
    for line in lines:
        if abs(round(line.size, 1) - body) < 0.5:
            margins[line.page] = min(margins.get(line.page, line.left), line.left)
    step = max(body * 1.5, 1.0)
    out: list[str] = []
    previous: tuple[int, int] | None = None
    for line in lines:
        text = line.text.replace("￾", "").strip()
        size = round(line.size, 1)
        if size in level_of and len(text) <= 150 and not text.endswith((".", ",", ";")):
            key = (level_of[size], line.page)
            if previous == key and out:
                out[-1] = f"{out[-1]} {text}"
            else:
                out.append("#" * key[0] + " " + text)
            previous = key
            continue
        previous = None
        indent = max(0, round((line.left - margins.get(line.page, line.left)) / step))
        out.append("  " * indent + text)
    return out


def _parse_json(text: str, max_depth: int) -> ParseResult:
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise OutlineParseError(f"invalid JSON: {exc}") from exc
    if isinstance(data, dict):
        items = next((data[k] for k in ("childs", "children", "chapters", "nodes", "outline") if isinstance(data.get(k), list)), [])
    elif isinstance(data, list):
        items = data
    else:
        items = []
    try:
        nodes = [node for item in items if (node := _json_node(item)) is not None]
    except RecursionError as exc:
        raise OutlineParseError("the JSON outline is nested too deeply") from exc
    return finalize(nodes, max_depth)


def _json_node(item: Any) -> DraftNode | None:
    if isinstance(item, str):
        title, pages = clean_title(item)
        return DraftNode(title=title, n_pages=pages) if title else None
    if not isinstance(item, dict):
        return None
    title, hinted = clean_title(str(item.get("title") or item.get("name") or ""))
    if not title:
        return None
    pages: float | None = hinted
    for key in ("n_pages", "targetPages", "target_pages", "pages"):
        value = item.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
            pages = float(value)
            break
    summary = strip_writing_instructions(str(item.get("summary") or item.get("description") or "")).strip()
    kids = next((item[k] for k in ("childs", "children", "sections") if isinstance(item.get(k), list)), [])
    return DraftNode(
        title=title,
        summary=summary,
        n_pages=pages,
        children=[node for kid in kids if (node := _json_node(kid)) is not None],
    )
