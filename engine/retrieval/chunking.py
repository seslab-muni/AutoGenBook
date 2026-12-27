"""Paragraph/sentence chunking to a token budget, with heading paths.

Rules (#152): split on paragraph and sentence boundaries, never inside a
sentence; a chunk holds at most `budget` approximate tokens (words and
punctuation marks; a single sentence longer than the budget becomes its own
chunk); consecutive pieces of one over-long paragraph overlap by one sentence;
tables and code blocks are kept whole; slides are chunked per slide; the
heading path ("Doc › Chapter › Section") is prefixed to the indexed text and
kept as metadata.
"""

from __future__ import annotations

import re
from pathlib import Path

from engine.retrieval.ids import make_cite_key, make_rid, source_id_from_path
from engine.retrieval.types import Block, Chunk, ExtractedDoc

_TOKEN_RE = re.compile(r"\w+|[^\w\s]", re.UNICODE)
_ABBREVIATIONS = {
    "e.g", "i.e", "etc", "vs", "dr", "mr", "mrs", "ms", "prof", "no", "fig", "eq", "vol", "pp", "p", "ch", "sec", "cf",
    "al", "approx", "jr", "sr", "st", "tzv", "např", "atd", "apod", "tj", "resp", "tzn", "př", "str", "obr", "tab", "kap",
    "doc", "ing", "mgr", "bc", "phd", "cca", "mj", "popř", "srov", "viz", "z.b", "usw", "bzw", "vgl",
}
# A sentence end: its punctuation, the closing quotes and brackets that belong to the sentence
# (group 1, kept with it, #409), then the space before the next sentence.
_SENTENCE_END_RE = re.compile(r"(?<=[.!?…])([\"'”’»)\]]*)\s+(?=[\"'“„«(\[]?[A-ZÀ-ŽА-Я0-9])")


def count_tokens(text: str) -> int:
    return len(_TOKEN_RE.findall(text))


def sentence_spans(text: str) -> list[tuple[int, int]]:
    """`(start, end)` of every sentence of `text` (offsets into `text` itself,
    surrounding whitespace excluded, closing quotes and brackets after its full
    stop included); abbreviations and decimals do not end one."""
    spans: list[tuple[int, int]] = []
    start = 0

    def add(begin: int, end: int) -> None:
        piece = text[begin:end]
        stripped = piece.strip()
        if stripped:
            lead = len(piece) - len(piece.lstrip())
            spans.append((begin + lead, begin + lead + len(stripped)))

    for match in _SENTENCE_END_RE.finditer(text):
        end = match.start() + len(match.group(1))
        candidate = text[start:end].strip()
        last_word = re.findall(r"([\w.]+)[.!?…][\"'”’»)\]]*$", candidate)
        if last_word:
            word = last_word[0].rstrip(".").casefold()
            if word in _ABBREVIATIONS or (len(word) == 1 and word.isalpha()):
                continue
        add(start, end)
        start = match.end()
    add(start, len(text))
    return spans


def split_sentences(text: str) -> list[str]:
    """Regex sentence splitter that keeps abbreviations and decimals intact."""
    text = re.sub(r"\s+", " ", text).strip()
    return [text[a:b] for a, b in sentence_spans(text)]


def _piece_breaks(group: list[tuple[int, int]], breaks: list[tuple[int, int]]) -> tuple[tuple[int, int], ...]:
    """The page breaks of a piece made of the sentences `group` (spans in the block's collapsed
    text, joined with one space), from the block's `breaks` in that text: one before the piece is a
    leading `(0, page)`; one inside a sentence keeps its place; one between two sentences moves to
    the start of the later one."""
    first = group[0][0]
    out: list[tuple[int, int]] = []
    before = [p for o, p in breaks if o <= first]
    if before:
        out.append((0, max(before)))
    offset = 0
    for index, (a, b) in enumerate(group):
        gap_start = group[index - 1][1] if index else first
        for o, p in breaks:
            if (gap_start < o <= a and index) or a < o < b:
                out.append((offset + max(0, o - a), p))
        offset += (b - a) + 1
    return tuple(out)


class _Builder:
    def __init__(self, doc: ExtractedDoc, doc_index: int, root: Path, budget: int) -> None:
        self.doc = doc
        self.doc_index = doc_index
        self.budget = budget
        path = Path(doc.path)
        self.source_path = str(path)
        self.source_id = source_id_from_path(path, root)
        self.name = Path(doc.rel_path).stem.replace("_", " ")
        self.chunks: list[Chunk] = []
        self.per_loc_counter: dict[str, int] = {}
        self.section = 0

    def emit(
        self, text: str, heading_path: list[str], page: int | None, slide: int | None, kind: str,
        page_breaks: tuple[tuple[int, int], ...] = (),
    ) -> None:
        lead = len(text) - len(text.lstrip())
        text = text.strip()
        if not text:
            return
        page_breaks = tuple((max(0, o - lead), p) for o, p in page_breaks if o - lead < len(text))
        if page is not None:
            loc_base = f"page {page}"
        elif slide is not None:
            loc_base = f"slide {slide}"
        else:
            loc_base = "chunk"
        index = self.per_loc_counter.get(loc_base, 0) + 1
        self.per_loc_counter[loc_base] = index
        loc = f"chunk {index}" if loc_base == "chunk" else f"{loc_base}, chunk {index}"
        self.chunks.append(
            Chunk(
                source_path=self.source_path,
                rel_path=self.doc.rel_path,
                source_id=self.source_id,
                loc=loc,
                rid=make_rid(self.source_id, loc_base, index),
                cite_key=make_cite_key(self.source_id, loc_base, index),
                text=text,
                heading_path=list(heading_path),
                page=page,
                slide=slide,
                section=self.section,
                position=len(self.chunks),
                doc=self.doc_index,
                lang=self.doc.lang,
                kind=kind,
                page_breaks=page_breaks,
            )
        )

    def flush_section(self, blocks: list[Block], heading_path: list[str]) -> None:
        if not blocks:
            return
        current: list[str] = []
        current_breaks: list[tuple[int, int]] = []  # page breaks of the blocks, offsets in the joined text
        current_tokens = 0
        current_page: int | None = None
        current_slide: int | None = None

        def flush() -> None:
            nonlocal current, current_tokens, current_breaks
            if current:
                self.emit("\n\n".join(current), heading_path, current_page, current_slide, "slide" if current_slide else "text",
                          tuple(current_breaks))
            current = []
            current_breaks = []
            current_tokens = 0

        for block in blocks:
            if block.kind in {"table", "code"}:
                flush()
                self.emit(block.text, heading_path, block.page, block.slide, block.kind)
                continue
            tokens = count_tokens(block.text)
            new_page = block.page != current_page and current and block.page is not None
            if tokens > self.budget:
                flush()
                current_page, current_slide = block.page, block.slide
                # `split_long` works on the text with its whitespace collapsed: find the pieces, and
                # place the page breaks, in that same text.
                norm = re.sub(r"\s+", " ", block.text).strip()
                norm_breaks = [(len(re.sub(r"\s+", " ", block.text[:o]).lstrip()), p) for o, p in block.page_breaks]
                for group in self.split_long_spans(norm):
                    piece = " ".join(norm[a:b] for a, b in group)
                    # The piece keeps the block's page (so its key is the one it always had); its page
                    # breaks are mapped through its sentences (no search: a piece drops what lies between
                    # them, such as a closing quote after a full stop).
                    breaks = _piece_breaks(group, norm_breaks)
                    self.emit(piece, heading_path, block.page, block.slide, "slide" if block.slide else "text", breaks)
                continue
            if current and (current_tokens + tokens > self.budget or new_page):
                flush()
            if not current:
                current_page, current_slide = block.page, block.slide
            base = sum(len(t) + 2 for t in current)  # where this block starts in the joined text
            current_breaks.extend((base + o, p) for o, p in block.page_breaks)
            current.append(block.text)
            current_tokens += tokens
        flush()

    def split_long(self, text: str) -> list[str]:
        norm = re.sub(r"\s+", " ", text).strip()
        return [" ".join(norm[a:b] for a, b in group) for group in self.split_long_spans(norm)]

    def split_long_spans(self, norm: str) -> list[list[tuple[int, int]]]:
        """The pieces of an over-long block as groups of its sentences' spans in `norm` (its
        whitespace-collapsed text): a piece is `" ".join` of them (`split_long`)."""
        groups: list[list[tuple[int, int]]] = []
        group: list[tuple[int, int]] = []
        tokens = 0
        for span in sentence_spans(norm):
            n = count_tokens(norm[span[0]:span[1]])
            if group and tokens + n > self.budget:
                groups.append(group)
                overlap = group[-1]
                group = [overlap] if count_tokens(norm[overlap[0]:overlap[1]]) + n <= self.budget else []
                tokens = sum(count_tokens(norm[a:b]) for a, b in group)
            group.append(span)
            tokens += n
        if group:
            groups.append(group)
        return groups


def chunk_document(doc: ExtractedDoc, doc_index: int, root: Path, budget: int = 400) -> list[Chunk]:
    builder = _Builder(doc, doc_index, root, budget)
    stack: list[tuple[int, str]] = []
    pending: list[Block] = []

    def heading_path() -> list[str]:
        return [builder.name] + [title for _level, title in stack]

    for block in doc.blocks:
        if block.kind == "heading":
            builder.flush_section(pending, heading_path())
            pending = []
            builder.section += 1
            while stack and stack[-1][0] >= max(1, block.level):
                stack.pop()
            stack.append((max(1, block.level), block.text.strip()))
            continue
        pending.append(block)
    builder.flush_section(pending, heading_path())
    return builder.chunks
