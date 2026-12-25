"""Citation clusters and the bibliography rendered with pandoc's citeproc.

The stored Markdown is style-neutral (`[kb_<source_id>_page_3_1]`); this
module is the only place a citation style is applied. Every cluster of a
document is rendered in one pandoc call, in document order, so numbered
styles number by first citation and author-date styles disambiguate
(2020a/2020b) across the whole document. The caller substitutes the rendered
strings into its Markdown, so the Markdown, LaTeX and PDF outputs and the web
preview (the API calls this same function) all show the same text.

Locators are bare page numbers (`[@id, 3]`): citeproc reads a bare number as
a page locator in every locale and prints the language's own label (`p.`,
`s.`, `S.`).
"""

from __future__ import annotations

import json
import re
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Container, Sequence

from engine.assemble.latex import pandoc_env
from engine.assemble.styles import CitationStyle

if TYPE_CHECKING:
    from engine.assemble.citations import CitationIndex

# Book language -> CSL locale. A value that already names a region is kept.
_LOCALES = {
    "cs": "cs-CZ", "sk": "sk-SK", "en": "en-US", "de": "de-DE", "pl": "pl-PL", "fr": "fr-FR", "es": "es-ES",
    "it": "it-IT", "pt": "pt-PT", "nl": "nl-NL", "hu": "hu-HU", "uk": "uk-UA",
}
# pandoc's citeproc already prints the locale's quotation marks; a `Quoted`
# element only appears in item fields that carry their own quotes.
_QUOTES = ("“", "”", "‘", "’")
LOCATOR_RE = re.compile(r"^\d+(?:\s*[-–,]\s*\d+)*$")
# Markdown-special characters of rendered text are escaped. Brackets stay bare
# (`\\[` would read as display math in the LaTeX conversion, which enables
# tex_math_single_backslash) except inside a notes style's `^[...]` footnote,
# where they are written as character references so a `]` in a title cannot
# close the note.
_MD_SPECIAL = re.compile(r"([\\`*_<>$~^|]|&(?=#?\w+;))")  # `&` only where it would start an entity
_BRACKETS = {"[": "&#91;", "]": "&#93;"}


# Bump when the rendered text changes for the same input (escaping, ordering...):
# the API's preview cache and ETags include it.
RENDERER_VERSION = "1"

# A parenthetical another step set right after a citation marker (the figure
# renderer's "(Tab. 2.1)", issue #337), written between these marks without its
# parentheses. A citation the style prints in parentheses takes it in: one
# parenthesis, the two parts apart by a semicolon - "(9, s. 1; tab. 2.1)",
# "(Alter, 2008, p. 3; Fig. 1.1)" - as a typesetter joins two parentheticals
# side by side; the semicolon keeps it apart from the citation's locator (a
# comma would read as the source's own table). A citation in square brackets
# ("[9]") or a footnote leaves it in its own parentheses: inside the brackets it
# would read as a place in the source. `close_adjoined` writes the parentheses
# of every one not taken in.
# Private-use characters: never whitespace (`str.strip`, `\\s`) nor line breaks, never escaped by pandoc.
ADJOIN_OPEN, ADJOIN_CLOSE = "\ue000", "\ue001"
_ADJOINED_RE = re.compile(rf"^[ \t]*{ADJOIN_OPEN}([^{ADJOIN_OPEN}{ADJOIN_CLOSE}\n]*){ADJOIN_CLOSE}")
_ADJOIN_RE = re.compile(rf"{ADJOIN_OPEN}([^{ADJOIN_OPEN}{ADJOIN_CLOSE}]*){ADJOIN_CLOSE}")


def parenthetical_inner(rendered: str) -> str | None:
    """The text inside a rendered citation that is one parenthesis ("(9, s. 1)"
    -> "9, s. 1"); None for any other form ("[9]", "(a) and (b)")."""
    if len(rendered) < 2 or rendered[0] != "(" or rendered[-1] != ")":
        return None
    depth = 0
    for i, ch in enumerate(rendered):
        depth += 1 if ch == "(" else -1 if ch == ")" else 0
        if depth == 0 and i < len(rendered) - 1:
            return None
    return rendered[1:-1] if depth == 0 else None


def close_adjoined(text: str) -> str:
    """Every adjoined parenthetical not taken into a citation, in its own parentheses."""
    return _ADJOIN_RE.sub(r"(\1)", text) if ADJOIN_OPEN in text else text


class CiteprocError(RuntimeError):
    pass


@dataclass(frozen=True)
class CiteItem:
    """One source in a citation cluster; `locator` is a page locator
    (`"3"`, `"3, 7"`, `"3-7"`) or empty."""

    id: str
    locator: str = ""


@dataclass(frozen=True)
class Rendered:
    markdown: str
    text: str


@dataclass(frozen=True)
class BibliographyEntry:
    id: str
    label: str  # `[1]` / `1.` in numbered styles, empty otherwise
    markdown: str
    text: str


@dataclass
class CiteprocResult:
    style: CitationStyle
    citations: list[Rendered] = field(default_factory=list)
    bibliography: list[BibliographyEntry] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def csl_locale(language: str) -> str:
    language = (language or "en").strip()
    if "-" in language:
        return language
    return _LOCALES.get(language.lower(), "en-US")


def render_citations(
    clusters: Sequence[Sequence[CiteItem]],
    items: Sequence[dict[str, Any]],
    style: CitationStyle,
    language: str,
    *,
    pandoc: str = "pandoc",
    timeout: float = 120.0,
) -> CiteprocResult:
    """Render `clusters` (document order) and the bibliography of every item
    they cite. `items` are CSL-JSON items keyed by their `id`; a cluster may
    only cite ids present in `items`."""
    result = CiteprocResult(style=style)
    if not clusters:
        return result
    by_id = {str(item["id"]): item for item in items}
    safe: dict[str, str] = {}  # item id -> pandoc citation key (ids can hold any character)
    for cluster in clusters:
        for cite in cluster:
            if cite.id not in by_id:
                raise CiteprocError(f"citation of '{cite.id}' has no bibliographic item")
            if cite.locator and not LOCATOR_RE.match(cite.locator):
                raise CiteprocError(f"invalid locator '{cite.locator}' for '{cite.id}'")
            safe.setdefault(cite.id, f"r{len(safe) + 1}")
    original = {key: item_id for item_id, key in safe.items()}
    source = "\n\n".join(
        f"::: {{#c{i}}}\n[" + "; ".join(f"@{safe[c.id]}" + (f", {c.locator}" if c.locator else "") for c in cluster) + "]\n:::"
        for i, cluster in enumerate(clusters)
    ) + "\n\n::: {#refs}\n:::\n"
    references = [{**by_id[item_id], "id": key} for item_id, key in safe.items()]
    with tempfile.TemporaryDirectory(prefix="engine_citeproc_") as tmp:
        bib = Path(tmp) / "references.json"
        bib.write_text(json.dumps(references, ensure_ascii=False), encoding="utf-8")
        try:
            proc = subprocess.run(
                [pandoc, "-f", "markdown", "-t", "json", "--citeproc", "--csl", str(style.path),
                 "--bibliography", str(bib), "-M", f"lang={csl_locale(language)}"],
                input=source, capture_output=True, text=True, timeout=timeout, check=False, env=pandoc_env(),
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise CiteprocError(f"pandoc citeproc failed: {exc}") from exc
    if proc.returncode != 0:
        raise CiteprocError(f"pandoc citeproc failed: {proc.stderr.strip()[:500]}")
    result.warnings = [line.strip() for line in proc.stderr.splitlines() if line.strip()]
    writer = _Writer()
    cluster_writer = _Writer(brackets=style.format == "note")
    rendered: dict[int, Rendered] = {}
    for block in json.loads(proc.stdout).get("blocks", []):
        if block.get("t") != "Div":
            continue
        (ident, _classes, _kv), content = block["c"]
        if ident == "refs":
            result.bibliography = [entry for entry in (_entry(b, original, writer) for b in content) if entry]
        elif ident.startswith("c") and ident[1:].isdigit():
            inlines = [inline for b in content if b.get("t") in ("Para", "Plain") for inline in b["c"]]
            rendered[int(ident[1:])] = _bracket_safe(cluster_writer.render(inlines))
    result.citations = [rendered.get(i, Rendered("", "")) for i in range(len(clusters))]
    return result


def _bracket_safe(rendered: Rendered) -> Rendered:
    """A cluster lands inside other Markdown (a sentence, a figure's alt text):
    unbalanced brackets from record text (a file name `report]final.pdf`)
    become character references so they cannot close the surrounding span."""
    depth = 0
    for ch in rendered.markdown:
        depth += 1 if ch == "[" else -1 if ch == "]" else 0
        if depth < 0:
            break
    if depth == 0:
        return rendered
    return Rendered("".join(_BRACKETS.get(ch, ch) for ch in rendered.markdown), rendered.text)


def _entry(block: dict[str, Any], original: dict[str, str], writer: "_Writer") -> BibliographyEntry | None:
    if block.get("t") != "Div":
        return None
    (ident, _classes, _kv), content = block["c"]
    key = ident.removeprefix("ref-")
    if key not in original:
        return None
    inlines = [inline for b in content if b.get("t") in ("Para", "Plain") for inline in b["c"]]
    label = ""
    body = inlines
    if inlines and inlines[0].get("t") == "Span" and "csl-left-margin" in inlines[0]["c"][0][1]:
        label = writer.render(inlines[0]["c"][1]).text.strip()
        body = inlines[1:]
    rendered = writer.render(body)
    return BibliographyEntry(original[key], label, rendered.markdown.strip(), rendered.text.strip())


class _Writer:
    """Pandoc JSON inlines -> (Markdown, plain text)."""

    def __init__(self, *, brackets: bool = False) -> None:
        self.brackets = brackets

    def render(self, inlines: list[dict[str, Any]]) -> Rendered:
        md: list[str] = []
        text: list[str] = []
        for inline in inlines:
            m, t = self._inline(inline)
            md.append(m)
            text.append(t)
        return Rendered("".join(md), "".join(text))

    @staticmethod
    def _pair(rendered: Rendered) -> tuple[str, str]:
        return rendered.markdown, rendered.text

    def _inline(self, node: dict[str, Any]) -> tuple[str, str]:
        kind = node.get("t")
        c = node.get("c")
        if kind == "Str":
            md = _MD_SPECIAL.sub(r"\\\1", c)
            if self.brackets:
                md = "".join(_BRACKETS.get(ch, ch) for ch in md)
            return md, c
        if kind in ("Space", "SoftBreak", "LineBreak"):
            return " ", " "
        if kind in ("Emph", "Strong"):
            inner = self.render(c)
            mark = "*" if kind == "Emph" else "**"
            return (f"{mark}{inner.markdown}{mark}" if inner.markdown.strip() else inner.markdown), inner.text
        if kind == "Quoted":
            single = c[0].get("t") == "SingleQuote"
            open_q, close_q = (_QUOTES[2], _QUOTES[3]) if single else (_QUOTES[0], _QUOTES[1])
            inner = self.render(c[1])
            return f"{open_q}{inner.markdown}{close_q}", f"{open_q}{inner.text}{close_q}"
        if kind == "Link":
            inner = self.render(c[1])
            url = c[2][0]
            if url.startswith(("http://", "https://")):
                return f"[{inner.markdown}](<{url}>)", inner.text
            return inner.markdown, inner.text
        if kind == "Cite":
            return self._pair(self.render(c[1]))
        if kind == "Code":
            fence = "``" if "`" in c[1] else "`"
            return f"{fence} {c[1]} {fence}" if fence == "``" else f"`{c[1]}`", c[1]
        if kind in ("Span", "Underline", "Strikeout", "Superscript", "Subscript", "SmallCaps", "Note"):
            if kind == "Span":
                content = c[1]
            elif kind == "Note":  # blocks; only note styles produce these
                content = [inline for block in c if block.get("t") in ("Para", "Plain") for inline in block["c"]]
            else:
                content = c
            return self._pair(self.render(content))
        if kind in ("RawInline", "Math"):
            return c[1], c[1]
        return "", ""


# --- whole documents -----------------------------------------------------------------------------

ItemLookup = Callable[[str], "tuple[CiteItem, dict[str, Any]] | None"]


@dataclass
class DocumentCitations:
    """A document's sections with every citation marker replaced by its
    rendered cluster. `clusters` maps a cluster signature (its marker keys,
    `|`-joined, as written) to the rendering: the web preview looks clusters
    up by signature, so it needs no citeproc of its own."""

    sections: list[tuple[str, str]] = field(default_factory=list)
    clusters: dict[str, Rendered] = field(default_factory=dict)
    bibliography: list[BibliographyEntry] = field(default_factory=list)
    unresolved: dict[str, list[str]] = field(default_factory=dict)  # marker key -> section keys citing it
    items: list[dict[str, Any]] = field(default_factory=list)  # the CSL items cited
    warnings: list[str] = field(default_factory=list)


def cluster_signature(keys: Sequence[str]) -> str:
    return "|".join(keys)


def _merge_locators(locators: Sequence[str]) -> str:
    parts: list[str] = []
    for locator in locators:
        for part in (p.strip() for p in locator.split(",")):
            if part and part not in parts:
                parts.append(part)
    parts.sort(key=lambda p: (0, int(p)) if p.isdigit() else (1, 0))
    return ", ".join(parts)


def render_document(
    sections: Sequence[tuple[str, str]],
    index: "CitationIndex",
    item_for: ItemLookup,
    style: CitationStyle,
    language: str,
    *,
    unresolved_item: Callable[[str], dict[str, Any]] | None = None,
    raw_tex: Container[str] = (),
    pandoc: str = "pandoc",
    timeout: float = 120.0,
) -> DocumentCitations:
    """Render the citation markers of `sections` ((key, Markdown) in document
    order) in one citeproc pass. `item_for(marker_key)` names the source a
    marker cites: its `CiteItem` (source id + page locator) and CSL item.
    Markers of one source in one cluster merge into one citation with the
    pages joined; a marker nobody can resolve is cited through
    `unresolved_item(key)` (default: an item titled with the key) so it stays
    visible in the text and is reported in `unresolved`. Sections whose keys
    are in `raw_tex` are LaTeX (legacy `.tex` section files): they get the
    plain-text rendering, TeX-escaped."""
    from engine.assemble.citations import find_citations, merge_adjacent

    out = DocumentCitations()
    items: dict[str, dict[str, Any]] = {}
    clusters: list[list[CiteItem]] = []
    placed: list[tuple[int, int, int, int]] = []  # (section index, start, end, cluster index)
    signatures: list[str] = []
    for s_index, (section_key, text) in enumerate(sections):
        for match in merge_adjacent(text, find_citations(text, index)):
            by_source: dict[str, list[str]] = {}
            for key in match.keys:
                found = item_for(key)
                if found is None:
                    out.unresolved.setdefault(key, [])
                    if section_key not in out.unresolved[key]:
                        out.unresolved[key].append(section_key)
                    item = (unresolved_item or _unresolved_item)(key)
                    found = (CiteItem(str(item["id"])), item)
                cite, item = found
                items.setdefault(cite.id, item)
                by_source.setdefault(cite.id, [])
                if cite.locator:
                    by_source[cite.id].append(cite.locator)
            clusters.append([CiteItem(sid, _merge_locators(locs)) for sid, locs in by_source.items()])
            placed.append((s_index, match.start, match.end, len(clusters) - 1))
            signatures.append(cluster_signature(match.keys))
    out.items = list(items.values())
    result = render_citations(clusters, out.items, style, language, pandoc=pandoc, timeout=timeout)
    out.bibliography = result.bibliography
    out.warnings = result.warnings
    for signature, rendered in zip(signatures, result.citations):
        out.clusters.setdefault(signature, rendered)
    texts = [text for _key, text in sections]
    note = style.format == "note"
    for s_index, start, end, c_index in reversed(placed):
        text = texts[s_index]
        key = sections[s_index][0]
        rendered = _tex_escape(result.citations[c_index].text) if key in raw_tex else result.citations[c_index].markdown
        if note and key in raw_tex:
            texts[s_index] = text[:start].rstrip(" ") + f"\\footnote{{{rendered}}}" + text[end:]
        elif note:  # a notes style cites in a footnote attached to the preceding word
            texts[s_index] = _before_footnote(text[:start]) + f"^[{rendered}]" + text[end:]
        else:
            after = text[end:]
            adjoined = _ADJOINED_RE.match(after)
            inner = parenthetical_inner(rendered) if adjoined else None
            if adjoined and inner is not None:
                texts[s_index] = text[:start] + f"({inner}; {adjoined.group(1)})" + after[adjoined.end():]
            else:
                texts[s_index] = text[:start] + rendered + after
    out.sections = [(key, texts[i]) for i, (key, _text) in enumerate(sections)]
    return out


_TEX_SPECIAL = {"\\": r"\textbackslash{}", "{": r"\{", "}": r"\}", "&": r"\&", "%": r"\%", "$": r"\$",
                "#": r"\#", "_": r"\_", "~": r"\textasciitilde{}", "^": r"\textasciicircum{}"}


def _tex_escape(text: str) -> str:
    return "".join(_TEX_SPECIAL.get(ch, ch) for ch in text)


def _before_footnote(text: str) -> str:
    """Text before a `^[...]` footnote: trailing spaces removed (the footnote
    attaches to the word), except after a list marker or at a line start."""
    stripped = text.rstrip(" \t")
    line = stripped.rsplit("\n", 1)[-1]
    if not stripped or stripped.endswith("\n") or re.fullmatch(r"\s*(?:[-*+]|\d+[.)])", line):
        return text
    return stripped


def _unresolved_item(key: str) -> dict[str, Any]:
    return {"id": f"unresolved:{key}", "type": "document", "title": key}
