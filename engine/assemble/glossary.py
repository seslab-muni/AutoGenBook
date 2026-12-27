"""Chapter digests and the glossary in the assembled document.

A chapter's digest (`engine/digest.py`, or the authors' version the web API
writes into `digests.json`) closes the chapter: its summary, then its key
terms, each pointing to the section that defines or first uses the term. The
glossary before the reference list is built from all chapters' key terms
with no model call, in alphabetical order (Czech collation for a Czech book).
A term that chapters define differently is listed with every definition and
its section: the glossary shows the conflict, never picks one.

Headings are unnumbered and stay out of the table of contents (pandoc's
`.unnumbered .unlisted`). A pointer is a link to the section heading
(`#sec_<key>`), which LaTeX/PDF and Word keep as a working link; the
Markdown file rewrites it to the anchor Markdown viewers derive from the
heading (`markdown.markdown_for_humans`).
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Mapping, Sequence

HEADINGS = {
    "cs": {"summary": "Shrnutí", "terms": "Klíčové pojmy", "glossary": "Slovník pojmů", "see": "viz"},
    "en": {"summary": "Summary", "terms": "Key terms", "glossary": "Glossary", "see": "see"},
}


def headings(language: str) -> dict[str, str]:
    return HEADINGS["cs"] if (language or "").lower().startswith("cs") else HEADINGS["en"]


def section_anchor(key: str) -> str:
    """The heading id a pointer to section `key` links to: no hyphen, which babel-czech makes
    active in LaTeX label names (`engine/assemble/latex.py`)."""
    return "sec_" + key.replace("-", "_")


def term_key(term: str) -> str:
    """Terms compared as one: case and spacing ignored, outer punctuation dropped."""
    return " ".join(str(term or "").casefold().split()).strip(" .,:;\"'()[]")


def definition_key(definition: str) -> str:
    return " ".join(str(definition or "").casefold().split()).rstrip(" .")


# Czech alphabetical order: č, ch, ř, š, ž are letters of their own (ch after h);
# acute, ring and the caron on d, t, n only break ties.
_CZECH_ORDER = "a b c č d e f g h ch i j k l m n o p q r ř s š t u v w x y z ž".split()
_CZECH_RANK = {letter: i for i, letter in enumerate(_CZECH_ORDER)}
_CZECH_SECONDARY = {"á": "a", "ď": "d", "é": "e", "ě": "e", "í": "i", "ň": "n", "ó": "o", "ť": "t", "ú": "u", "ů": "u", "ý": "y"}


def _czech_key(text: str) -> tuple[Any, ...]:
    folded = text.casefold()
    primary: list[tuple[int, str]] = []
    secondary: list[int] = []
    i = 0
    while i < len(folded):
        ch = folded[i]
        if ch == "c" and folded[i + 1 : i + 2] == "h":
            primary.append((1, f"{_CZECH_RANK['ch']:03d}"))
            secondary.append(0)
            i += 2
            continue
        base = _CZECH_SECONDARY.get(ch, ch)
        if base not in _CZECH_RANK:
            # A letter with an accent Czech does not use (ö, ü, ä): its base letter's place.
            stripped = unicodedata.normalize("NFKD", ch)[0]
            base = stripped if stripped in _CZECH_RANK else base
        if ch.isdigit():
            primary.append((0, ch))  # digits before letters, as CLDR orders them
        elif base in _CZECH_RANK:
            primary.append((1, f"{_CZECH_RANK[base]:03d}"))
        elif ch.isalnum():
            primary.append((2, ch))  # other scripts after the Czech alphabet
        else:
            i += 1
            continue  # spaces and punctuation are ignored at the first level
        secondary.append(1 if base != ch else 0)
        i += 1
    return (tuple(primary), tuple(secondary), folded)


def _default_key(text: str) -> tuple[Any, ...]:
    folded = text.casefold()
    plain = "".join(c for c in unicodedata.normalize("NFKD", folded) if not unicodedata.combining(c))
    return (re.sub(r"[^\w]+", "", plain), folded)


def collation_key(language: str) -> Callable[[str], tuple[Any, ...]]:
    return _czech_key if (language or "").lower().startswith("cs") else _default_key


@dataclass
class Sense:
    """One definition of a term and the sections that point to it (book order)."""

    definition: str
    sections: list[str] = field(default_factory=list)
    chapters: list[str] = field(default_factory=list)


@dataclass
class GlossaryEntry:
    term: str
    senses: list[Sense] = field(default_factory=list)

    @property
    def conflict(self) -> bool:
        """Chapters define the term differently: shown to the author, never resolved."""
        return len(self.senses) > 1


def build_glossary(chapters: Iterable[tuple[str, Sequence[Mapping[str, Any]]]], *, language: str) -> list[GlossaryEntry]:
    """`chapters`: (chapter key, its key terms) in book order -> the glossary,
    alphabetical. The first wording of a term names its entry."""
    entries: dict[str, GlossaryEntry] = {}
    for chapter, terms in chapters:
        for term in terms:
            name = " ".join(str(term.get("term") or "").split())
            definition = " ".join(str(term.get("definition") or "").split())
            if not name or not definition:
                continue
            entry = entries.setdefault(term_key(name), GlossaryEntry(term=name))
            sense = next((s for s in entry.senses if definition_key(s.definition) == definition_key(definition)), None)
            if sense is None:
                sense = Sense(definition=definition)
                entry.senses.append(sense)
            section = str(term.get("section") or "").strip()
            if section and section not in sense.sections:
                sense.sections.append(section)
            if chapter not in sense.chapters:
                sense.chapters.append(chapter)
    key = collation_key(language)
    return sorted(entries.values(), key=lambda e: key(e.term))


def digest_chapters(digests: Mapping[str, Mapping[str, Any]], order: Sequence[str]) -> list[tuple[str, list[Mapping[str, Any]]]]:
    """The digests' key terms by chapter, in `order` (the book's chapter keys)."""
    return [(key, list(digests[key].get("terms") or [])) for key in order if key in digests]


# A line that would start a Markdown block (heading, list item, quote, table row) if a paragraph began with it.
_BLOCK_START_RE = re.compile(r"^(\s*)(?:([#>|+*-])|(\d+)([.)]))(?=\s|$)")


def inline_text(text: str) -> str:
    """A definition or summary as one paragraph of Markdown: whitespace collapsed, angle
    brackets escaped (no raw HTML), and an opening block marker escaped (it stays text, not a
    list or a heading). Emphasis and math the author wrote are kept."""
    text = " ".join(str(text or "").split())
    text = re.sub(r"([<>])", r"\\\1", text)
    return _BLOCK_START_RE.sub(
        lambda m: m.group(1) + (f"\\{m.group(2)}" if m.group(2) else f"{m.group(3)}\\{m.group(4)}"), text, count=1
    )


def term_text(term: str) -> str:
    """A term inside `**...**`: what Markdown would read as markup escaped. Brackets become
    character references and parentheses stay: with `tex_math_single_backslash` on (both
    readers), `\\(...\\)` and `\\[...\\]` would be math."""
    text = re.sub(r"([\\`*_{}#+!|<>~])", r"\\\1", " ".join(str(term or "").split()))
    return text.replace("[", "&#91;").replace("]", "&#93;")


def _sentence(text: str) -> str:
    text = inline_text(text)
    return text if not text or text[-1] in ".!?…:;" else f"{text}."


Link = Callable[[str], "str | None"]


def _pointer(sections: Sequence[str], link: Link, see: str) -> str:
    links = [target for key in sections if (target := link(key))]
    return f" ({see} {', '.join(links)})" if links else ""


def chapter_digest_markdown(entry: Mapping[str, Any], *, language: str, level: int, link: Link) -> list[str]:
    """A chapter's closing parts: its summary and its key terms (Markdown blocks)."""
    names = headings(language)
    hashes = "#" * min(6, level)
    parts: list[str] = []
    summary = " ".join(_sentence(s.get("text")) for s in entry.get("summary") or [] if str(s.get("text") or "").strip())
    if summary:
        parts += [f"{hashes} {names['summary']} {{.unnumbered .unlisted}}", summary]
    items = []
    for term in entry.get("terms") or []:
        name, definition = " ".join(str(term.get("term") or "").split()), str(term.get("definition") or "")
        if name and definition.strip():
            section = str(term.get("section") or "").strip()
            items.append(f"- **{term_text(name)}**: {_sentence(definition)}{_pointer([section] if section else [], link, names['see'])}")
    if items:
        parts += [f"{hashes} {names['terms']} {{.unnumbered .unlisted}}", "\n".join(items)]
    return parts


def glossary_markdown(entries: Sequence[GlossaryEntry], *, language: str, level: int, link: Link) -> list[str]:
    """The glossary (Markdown blocks): one paragraph per term, every definition of a term with its sections."""
    if not entries:
        return []
    names = headings(language)
    parts = [f"{'#' * min(6, level)} {names['glossary']} {{.unnumbered}}"]
    for entry in entries:
        if len(entry.senses) == 1:
            sense = entry.senses[0]
            text = f"{_sentence(sense.definition)}{_pointer(sense.sections, link, names['see'])}"
        else:
            text = " ".join(
                f"{n}. {_sentence(s.definition)}{_pointer(s.sections, link, names['see'])}" for n, s in enumerate(entry.senses, start=1)
            )
        parts.append(f"**{term_text(entry.term)}**: {text}")
    return parts


def pointed_sections(digests: Mapping[str, Mapping[str, Any]]) -> set[str]:
    """Every section a key term points to (their headings get ids)."""
    return {str(t.get("section") or "").strip() for d in digests.values() for t in d.get("terms") or []} - {""}
