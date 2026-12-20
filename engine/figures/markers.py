"""The figure markers stored in section Markdown, and their validation.

Stored Markdown stays style-neutral, like citation markers: a figure is placed
by a paragraph of its own,

    ![<caption in the book's language>](fig:<figure id>)

and referred to in the prose by `[fig:<figure id>]`, which renders as the
figure's number with the language's abbreviation ("obr. 3.2", "Fig. 3.2").
Numbers, label words and the source credit are added at assembly and in the
web preview, never stored.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

ID_CHARS = r"A-Za-z0-9_"
# The caption may hold one level of brackets (a model citing inside it).
PLACEMENT_RE = re.compile(rf"!\[(?P<caption>(?:[^\[\]\n]|\[[^\[\]\n]*\])*)\]\(fig:(?P<id>[{ID_CHARS}]+)\)")
REFERENCE_RE = re.compile(rf"(?<![!\w])\[fig:(?P<id>[{ID_CHARS}]+)\](?!\()")
# "(see [fig:x])", "(viz [fig:x])", "([fig:x])": removed whole when the reference goes.
_PAREN_REF_RE = re.compile(rf"[ \t]*\((?:[^()\[\]\n]{{0,12}}[ \t])?\[fig:(?P<id>[{ID_CHARS}]+)\]\)")
# Code and math (pandoc's tex_math_dollars rule: an opening `$` followed by a
# non-space, a closing `$` after a non-space and not before a digit, so "$5 and
# $10" is no formula).
CODE_RE = re.compile(r"(```.*?```|~~~.*?~~~|`[^`\n]+`|\$\$.*?\$\$|(?<![\\$])\$(?=\S)[^$\n]*?(?<=\S)\$(?!\d))", re.DOTALL)
_GONE = "\x00"  # where a removed reference was, until the text around it is tidied
MAX_CAPTION = 200


@dataclass
class FigureCheck:
    body: str
    placed: list[str] = field(default_factory=list)  # in order of placement
    referenced: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)  # ids whose markers were dropped
    inserted: list[str] = field(default_factory=list)  # ids given a reference they lacked


def code_spans(text: str) -> list[tuple[int, int]]:
    return [(m.start(), m.end()) for m in CODE_RE.finditer(text)]


def _in_code(spans: list[tuple[int, int]], index: int) -> bool:
    return any(start <= index < end for start, end in spans)


def placements(text: str) -> list[tuple[str, str]]:
    """`(id, caption)` of every placement outside code, in document order."""
    spans = code_spans(text)
    return [(m.group("id"), m.group("caption").strip()) for m in PLACEMENT_RE.finditer(text) if not _in_code(spans, m.start())]


def references(text: str) -> list[str]:
    spans = code_spans(text)
    return [m.group("id") for m in REFERENCE_RE.finditer(text) if not _in_code(spans, m.start())]


def placed_ids(text: str) -> list[str]:
    return list(dict.fromkeys(figure_id for figure_id, _caption in placements(text)))


_PARAGRAPH_GAP_RE = re.compile(r"\n[ \t]*\n")


def _first_reference(text: str, figure_id: str) -> tuple[int, int] | None:
    """(start, end) of the paragraph holding the first `[fig:<figure_id>]`
    outside code, math and other figures' captions."""
    spans = code_spans(text)
    captions = [(m.start(), m.end()) for m in PLACEMENT_RE.finditer(text)]
    for match in REFERENCE_RE.finditer(text):
        if match.group("id") != figure_id or _in_code(spans, match.start()) or _in_code(captions, match.start()):
            continue
        gaps = [(m.start(), m.end()) for m in _PARAGRAPH_GAP_RE.finditer(text) if not _in_code(spans, m.start())]
        start = max((end for _s, end in gaps if end <= match.start()), default=0)
        end = min((begin for begin, _e in gaps if begin >= match.end()), default=len(text))
        return start, end
    return None


def referring_paragraph(text: str, figure_id: str) -> str:
    """The paragraph that first refers to `figure_id` (empty when none does)."""
    where = _first_reference(text, figure_id)
    return text[where[0] : where[1]].strip() if where else ""


def place_after_references(text: str, captions: dict[str, str]) -> str:
    """Place each figure of `captions` (id -> caption) as a paragraph of its
    own right after the paragraph that first refers to it; a figure the text
    never refers to, or already places, is left out. Blocks after it keep
    their indentation (a list item's continuation, indented code)."""
    placed = set(placed_ids(text))
    for figure_id, caption in captions.items():
        if figure_id in placed or not clean_caption(caption):
            continue
        lone = re.search(rf"(?:(?<=\n\n)|\A)[ \t]*\(?\[fig:{figure_id}\]\)?[ \t.]*(?=\n[ \t]*\n|\Z)", text)
        if lone is not None:  # the writer meant to place it there (it wrote the listing's form)
            text = text[: lone.start()] + f"![{clean_caption(caption)}](fig:{figure_id})" + text[lone.end() :]
            placed.add(figure_id)
            continue
        where = _first_reference(text, figure_id)
        if where is None:
            continue
        head, rest = text[: where[1]].rstrip(), re.sub(r"^(?:[ \t]*\n)+", "", text[where[1] :])
        text = f"{head}\n\n![{clean_caption(caption)}](fig:{figure_id})" + (f"\n\n{rest}" if rest.strip() else ("\n" if text.endswith("\n") else ""))
        placed.add(figure_id)
    return text


def table_markdown(rows: list[list[str]], *, escape: bool = True) -> str:
    """A rebuilt table as a Markdown pipe table, header row first (pandoc turns
    it into a LaTeX or DOCX table). `escape=False`: cells as printed, for a
    model to read (only pipes escaped)."""
    if not rows:
        return ""

    def cell(text: str) -> str:
        if not escape:
            return " ".join(str(text).split()).replace("|", "\\|")
        # Cells are printed as written: every character Markdown or pandoc would read as markup is
        # escaped - brackets, backslashes and ampersands as entities, since `\[` is display math
        # in the LaTeX build (`tex_math_single_backslash`).
        text = " ".join(str(text).split())
        text = text.replace("&", "&amp;").replace("\\", "&#92;").replace("[", "&#91;").replace("]", "&#93;")
        return re.sub(r"([|*_$<>`~^@])", r"\\\1", text)

    width = max(len(row) for row in rows)
    lines = ["| " + " | ".join(cell(c) for c in row + [""] * (width - len(row))) + " |" for row in rows]
    lines.insert(1, "|" + "---|" * width)
    return "\n".join(lines)


def clean_caption(caption: str) -> str:
    """One line of plain text: no bracketed parts (citation keys - the credit
    line cites the source - or anything that would end the marker), no
    emphasis around it, at most `MAX_CAPTION` characters."""
    text = re.sub(r"\[[^\]]*\]", "", caption)
    text = re.sub(r"[\[\]\r\n]+", " ", text)
    text = re.sub(r"\s+", " ", text).strip().strip("*_ ").strip()
    text = re.sub(r"\s+([.,;:])", r"\1", text)
    if len(text) > MAX_CAPTION:
        text = text[:MAX_CAPTION].rsplit(" ", 1)[0].rstrip(",;:") + "…"
    return text


def remove_references(text: str, keep: set[str] | frozenset[str]) -> tuple[str, list[str]]:
    """Remove every `[fig:<id>]` outside code and math whose id is not in
    `keep` - with the parentheses around it when it stood alone in them, and
    the space or list separator next to it - touching nothing else."""
    removed: list[str] = []

    def drop(match: re.Match[str]) -> str:
        if match.group("id") in keep:
            return match.group(0)
        removed.append(match.group("id"))
        return _GONE

    text = sub_outside(_PAREN_REF_RE, lambda m: "" if drop(m) == _GONE else m.group(0), text, code_spans(text))
    text = sub_outside(REFERENCE_RE, drop, text, code_spans(text))
    if _GONE in text:
        text = re.sub(rf"{_GONE}[ \t]*[,;][ \t]*", "", text)  # "[gone], [kb_x]" -> "[kb_x]"
        text = re.sub(rf"[ \t]*[,;][ \t]*{_GONE}", "", text)  # "[kb_x], [gone]" -> "[kb_x]"
        text = re.sub(rf"[ \t]*{_GONE}", "", text)
    return text, removed


_LONE_PARAGRAPH_RE = re.compile(rf"[ \t]*(?:\(?\[fig:[{ID_CHARS}]+\]\)?[ \t.,;]*)+[ \t]*")


_HEADING_LINE_RE = re.compile(r"(?m)(^#{1,6}[ \t][^\n]*(?:\n|$))")


def _blocks(text: str) -> list[str]:
    """`text` split into its blocks and the separators between them (odd items): blank
    lines, and a heading line, which is a block of its own even without blank lines."""
    out: list[str] = []
    for index, part in enumerate(re.split(r"(\n[ \t]*\n)", text)):
        if index % 2:
            out.append(part)
        else:
            out.extend(_HEADING_LINE_RE.split(part))
    return out


def drop_lone_references(text: str) -> str:
    """Paragraphs that are nothing but references ("[fig:x]", as the offer listing writes
    figures): placements the writer botched, never printed. Code is left alone."""
    protected: list[str] = []

    def protect(match: re.Match[str]) -> str:
        protected.append(match.group(0))
        return f"\x02{len(protected) - 1}\x02"

    parts = _blocks(CODE_RE.sub(protect, text))
    kept = [p for i, p in enumerate(parts) if i % 2 == 1 or not _LONE_PARAGRAPH_RE.fullmatch(p)]
    if len(kept) == len(parts):
        return text
    joined = re.sub(r"\n{3,}", "\n\n", re.sub(r"(?:\n[ \t]*\n){2,}", "\n\n", "".join(kept))).strip("\n")
    return re.sub(r"\x02(\d+)\x02", lambda m: protected[int(m.group(1))], joined)


def check_figures(body: str, allowed: set[str] | frozenset[str], *, placed_elsewhere: set[str] | frozenset[str] = frozenset()) -> FigureCheck:
    """Normalise and validate the figure markers of a section body.

    - A placement must use an id from `allowed`, at most once per section. It
      becomes a paragraph of its own, right after the paragraph it was written
      in, with its caption cleaned.
    - A reference must name a figure placed in this section or in another one
      (`placed_elsewhere`).
    - Every other marker is removed (a reference in parentheses with them).
    Code blocks, code spans and math are never changed.
    """
    removed: list[str] = []
    seen: set[str] = set()
    protected: list[str] = []

    def protect(match: re.Match[str]) -> str:
        protected.append(match.group(0))
        return f"\x01{len(protected) - 1}\x01"

    text = CODE_RE.sub(protect, body)
    out_parts: list[str] = []
    for part in re.split(r"(\n[ \t]*\n)", text):
        found = list(PLACEMENT_RE.finditer(part))
        if not found:
            out_parts.append(part)
            continue
        figures: list[str] = []
        pieces: list[str] = []
        pos = 0
        for match in found:
            pieces.append(part[pos : match.start()])
            pos = match.end()
            figure_id = match.group("id")
            if figure_id not in allowed or figure_id in seen:
                removed.append(figure_id)
                continue
            seen.add(figure_id)
            figures.append(f"![{clean_caption(match.group('caption'))}](fig:{figure_id})")
        pieces.append(part[pos:])
        rest = "".join(pieces)
        if rest.strip():
            # Only the gap the marker left is closed; indentation and the rest stay as written.
            rest = re.sub(r"(?<=\S)[ \t]{2,}(?=\S)", " ", rest).rstrip()
            rest = rest.lstrip("\n") if rest.strip() else ""
        else:
            rest = ""
        out_parts.append("\n\n".join(p for p in [rest, *figures] if p))
    joined = "".join(out_parts)
    # A paragraph that is nothing but references ("[fig:x]", as the offer listing writes
    # figures) is a placement the writer botched, not prose: it goes.
    joined = tidy_references(drop_lone_references(joined))
    placed = placed_ids(joined)
    joined, gone = remove_references(joined, set(placed) | set(placed_elsewhere))
    removed += gone
    joined, inserted = _refer_to_placed(joined)
    joined = re.sub(r"\x01(\d+)\x01", lambda m: protected[int(m.group(1))], joined)
    body_out = re.sub(r"\n{3,}", "\n\n", joined).strip()
    return FigureCheck(
        body=body_out, placed=placed, referenced=list(dict.fromkeys(references(body_out))),
        removed=list(dict.fromkeys(removed)), inserted=inserted,
    )


# Words that carry a reference in the sentence ("as shown in [fig:x]", "viz [fig:x]"): a marker
# after one of them is part of the sentence, not a bare one to put in parentheses.
CARRIER_WORDS = frozenset({  # right before the marker
    "see", "in", "on", "as", "from", "of", "and", "or", "with", "cf", "to", "by", "at", "under", "per", "like", "than",
    "for", "into", "between", "unlike", "versus", "vs", "is", "are", "was", "were", "be", "namely", "compare",
    "viz", "v", "ve", "na", "z", "ze", "a", "i", "s", "se", "podle", "dle", "jak", "do", "k", "ke", "o", "než", "nebo", "srov",
    "od", "u", "pro", "při", "po", "mezi", "za", "před", "oproti", "je", "jsou", "byl", "byla", "bylo", "tj", "shrnuje",
    "ukazuje", "zachycuje", "znázorňuje", "uvádí", "popisuje", "shows", "summarises", "summarizes", "illustrates", "depicts",
})
CLAUSE_CARRIERS = frozenset({"as", "see", "cf", "like", "jak", "viz", "srov", "podle", "dle"})  # up to three words before
# Only a sentence's end: before a comma the clause may go on with the reference as its subject.
_TRAILING_RE = re.compile(r"[ \t]*(?:[.!?…]|\Z)")
# The words of the clause before a marker (a soft line break is a space in Markdown).
_CLAUSE_RE = re.compile(r"[^,;:.!?()]*\Z")


def tidy_references(text: str) -> str:
    """References as a book prints them, whatever the writer typed (issue #264):

    - a bare reference closing a clause ("... improvement [fig:x]."), with no carrier word
      among the clause's three words before it ("as shown in [fig:x]", "jak ukazuje
      [fig:x]", "viz [fig:x]"), goes into parentheses
      ("... improvement ([fig:x]).", printed "(Tab. 2.1)");
    - a second reference to the same figure in one paragraph that stands alone in
      parentheses goes: one paragraph refers to a figure once unless the prose needs it;
    - code, math and protected spans (`\x01n\x01`) are left alone.
    Language-free: the renderer adds the labels; the web editor applies the same rules
    (`app/src/features/editor/lib/figures.ts:tidyReferences`)."""
    parts = _blocks(text)
    for index in range(0, len(parts), 2):
        parts[index] = _tidy_paragraph(parts[index])
    return "".join(parts)


def _tidy_paragraph(paragraph: str) -> str:
    if "[fig:" not in paragraph:
        return paragraph
    spans = code_spans(paragraph)
    seen: set[str] = set()
    out: list[str] = []
    pos = 0
    for match in REFERENCE_RE.finditer(paragraph):
        if _in_code(spans, match.start()):
            continue
        figure_id = match.group("id")
        before, after = paragraph[pos : match.start()], paragraph[match.end() :]
        alone = before.endswith("(") and after.startswith(")")
        clause = re.findall(r"\w+", _CLAUSE_RE.search(paragraph[: match.start()]).group(0))  # type: ignore[union-attr]
        opened = paragraph[: match.start()].count("(") - paragraph[: match.start()].count(")")
        bare = (
            not alone and not before.endswith("(") and bool(clause) and opened <= 0
            and clause[-1].casefold() not in CARRIER_WORDS
            and not any(w.casefold() in CLAUSE_CARRIERS for w in clause[-3:])
            and _TRAILING_RE.match(after) is not None
        )
        if figure_id in seen and (alone or bare):
            # A repeat: the reference goes with its parentheses and the space before them.
            if alone:
                before = re.sub(r"[ \t]*\($", "", before)
                pos = match.end() + 1
            else:
                before = before.rstrip(" \t")
                pos = match.end()
            out.append(before)
            continue
        out.append(before)
        out.append(f"({match.group(0)})" if bare else match.group(0))
        pos = match.end()
        seen.add(figure_id)
    out.append(paragraph[pos:])
    return "".join(out)


# The paragraph's one closing mark (not an ellipsis written as dots, not `:::`).
_PROSE_END_RE = re.compile(r"(?<![.:…])(?P<end>[.!?…:;])\s*$")
# A last line that is not running prose: a heading, quote, table row, fence, display math,
# a pandoc div, a horizontal rule or a setext underline.
_BLOCK_LINE_RE = re.compile(r"^\s*(?:#|>|\||\+[-=+]|```|~~~|\$\$|:::|([-*_])(?:\s*\1){2,}\s*$|=+\s*$)")


def _prose_line(line: str) -> bool:
    return bool(line.strip()) and not _BLOCK_LINE_RE.match(line) and not line.rstrip().endswith("\x01")


def _refer_to_placed(text: str) -> tuple[str, list[str]]:
    """Every placed figure is referred to in the prose: a placement the text never
    names gets `([fig:<id>])` at the end of the paragraph that introduces it - the
    prose paragraph right before it - inside its final punctuation ("... a celý
    proces (obr. 1.2)."). Only a paragraph whose last line is running prose takes
    it (never a heading, quote, table, code or math block, rule); a figure with no
    such paragraph right before it is left as it is. Code and math are protected
    placeholders (`\x01n\x01`) when this runs."""
    referenced = set(references(text))
    parts = re.split(r"(\n[ \t]*\n)", text)
    inserted: list[str] = []
    for i in range(2, len(parts), 2):
        match = PLACEMENT_RE.fullmatch(parts[i].strip())
        if match is None or match.group("id") in referenced:
            continue
        before = parts[i - 2]
        body = before.rstrip()
        lines = body.split("\n")
        if not _prose_line(lines[-1]) or not _prose_line(lines[0]) or PLACEMENT_RE.fullmatch(body.strip()):
            continue
        figure_id = match.group("id")
        end = _PROSE_END_RE.search(body)
        cut = end.start("end") if end else len(body)
        parts[i - 2] = f"{body[:cut]} ([fig:{figure_id}]){body[cut:]}" + before[len(body):]
        referenced.add(figure_id)
        inserted.append(figure_id)
    return "".join(parts), inserted


def sub_outside(pattern: re.Pattern[str], repl, text: str, spans: list[tuple[int, int]]) -> str:  # noqa: ANN001
    def guarded(match: re.Match[str]) -> str:
        return match.group(0) if _in_code(spans, match.start()) else repl(match)

    return pattern.sub(guarded, text)
