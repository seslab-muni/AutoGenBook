"""One citation resolver for every output.

Section Markdown carries `[cite_key]` markers (the API's `graph_import`
reads them with this module too). For compatibility the resolver
also accepts `\\cite{a,b}` (old writer prompts) and `\\footnote{Source:
RID:...}`. The final document gets numbered references `[n]` in order of
first appearance and a bibliography; LaTeX is produced from that same
Markdown, so both outputs share the numbering. Unknown keys are numbered too,
listed as unresolved in the bibliography and reported by the audit - never
silently dropped.

Besides the chunk keys of `kb_sources.json`, a source-level marker
(`engine.retrieval.ids.source_marker`: `[kb_<source_id>_page_<n>]`) is a known
citation of that source whenever the source is in the index.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable

from engine.retrieval.ids import kb_source_of, parse_kb_key

KEY_CHARS = r"A-Za-z0-9_.:\-"
_BRACKET_RE = re.compile(
    rf"(?<![!\w\]\\])\[(?P<body>[{KEY_CHARS}]+(?:\s*[,;]\s*[{KEY_CHARS}]+)*)\](?![(\[])"
)
_LATEX_CITE_RE = re.compile(r"\\cite[pt]?\*?(?:\[[^\]]*\])?\{(?P<body>[^{}]*)\}")
_FOOTNOTE_RE = re.compile(r"\\footnote\{\s*(?:Source|Zdroj)\s*:\s*(?P<body>[^{}]*)\}", re.IGNORECASE)
CODE_RE = re.compile(r"(```.*?```|~~~.*?~~~|`[^`\n]+`)", re.DOTALL)  # fenced blocks and inline code spans
KEY_PREFIXES = ("kb_", "web_", "RID:", "ref_", "doi:", "rw_")


@dataclass
class Reference:
    key: str
    kind: str = "kb"  # kb | web | unknown
    source_path: str = ""
    loc: str = ""
    excerpt: str = ""
    title: str = ""
    url: str = ""
    authors: list[str] = field(default_factory=list)
    year: str = ""
    doi: str = ""
    venue: str = ""
    rid: str = ""
    verified: bool | None = None
    source_id: str = ""  # the KB source a kb reference belongs to

    @property
    def file_name(self) -> str:
        return Path(self.source_path.replace("\\", "/")).name if self.source_path else ""


def _kb_source_id(key: str, rid: str) -> str:
    """The KB source of a passage: from its RID, else from its `kb_` key."""
    return kb_source_of(rid) or kb_source_of(key) or ""


class CitationIndex:
    def __init__(self) -> None:
        self.by_key: dict[str, Reference] = {}
        self.rid_to_key: dict[str, str] = {}
        self.sources: dict[str, str] = {}  # KB source_id -> source_path
        # KB source_id -> {"page" | "slide": how many}; from `kb_sources.json:sources`,
        # else the highest page/slide its chunks reach.
        self.extents: dict[str, dict[str, int]] = {}
        self._source_refs: dict[str, Reference] = {}

    def add(self, ref: Reference) -> None:
        if ref.kind == "kb" and not ref.source_id:
            ref.source_id = _kb_source_id(ref.key, ref.rid)
        self.by_key.setdefault(ref.key, ref)
        if ref.rid:
            self.rid_to_key.setdefault(ref.rid, ref.key)
        if ref.kind == "kb" and ref.source_id and ref.source_path:
            self.sources.setdefault(ref.source_id, ref.source_path)

    def add_source(self, source_id: str, source_path: str, extent: dict[str, int] | None = None) -> None:
        """A KB file, cited or not, with its page/slide count when it has one."""
        self.sources[source_id] = source_path
        if extent:
            self.extents[source_id] = dict(extent)

    @classmethod
    def from_kb_sources(cls, data: dict[str, Any] | None) -> "CitationIndex":
        index = cls()
        if not data:
            return index
        for source_id, entry in (data.get("sources") or {}).items():
            extent = {kind: int(entry[f"{kind}s"]) for kind in ("page", "slide") if isinstance(entry.get(f"{kind}s"), int)}
            index.add_source(str(source_id), str(entry.get("source_path") or ""), extent)
        recorded = set(index.extents)
        for chunk in data.get("chunks") or []:
            key = str(chunk.get("cite_key") or "")
            if not key:
                continue
            index.add(
                Reference(
                    key=key, kind="kb", source_path=str(chunk.get("source_path") or ""),
                    loc=str(chunk.get("loc") or ""), excerpt=str(chunk.get("excerpt") or ""),
                    rid=str(chunk.get("rid") or ""),
                )
            )
        for ref in list(index.by_key.values()):
            loc = locator_of(ref)
            if loc is not None and ref.source_id and ref.source_id not in recorded:
                kinds = index.extents.setdefault(ref.source_id, {})
                kinds[loc[0]] = max(kinds.get(loc[0], 0), loc[1])
        for key, entry in (data.get("cite_keys") or {}).items():
            if key in index.by_key:
                continue
            source = str(entry.get("source_path") or "")
            if entry.get("kind") == "web" or key.startswith("web_") or source.startswith(("http://", "https://")):
                # A web reference cited by a section (added after the KB entries).
                index.add(Reference(key=key, kind="web", title=str(entry.get("title") or ""),
                                    url=str(entry.get("url") or source), doi=str(entry.get("doi") or ""),
                                    loc=str(entry.get("loc") or ""), excerpt=str(entry.get("excerpt") or ""), verified=True))
                continue
            index.add(Reference(key=key, source_path=source, loc=str(entry.get("loc") or ""),
                                excerpt=str(entry.get("excerpt") or ""), rid=str(entry.get("rid") or "")))
        web_rids = {}
        for key, ref in index.by_key.items():
            if ref.kind == "web":
                web_rids[ref.url] = key
        for rid, entry in (data.get("rids") or {}).items():
            if rid.startswith("RID:web:") and str(entry.get("source_path") or "") in web_rids:
                index.rid_to_key.setdefault(rid, web_rids[str(entry.get("source_path"))])
                continue
            if rid not in index.rid_to_key:
                index.add(Reference(key=rid, source_path=str(entry.get("source_path") or ""),
                                    loc=str(entry.get("loc") or ""), excerpt=str(entry.get("excerpt") or ""), rid=rid))
        return index

    def web_references(self) -> list[Reference]:
        """The web references (with their RID) this index knows."""
        rid_of = {key: rid for rid, key in self.rid_to_key.items() if rid.startswith("RID:web:")}
        out = []
        for key, ref in self.by_key.items():
            if ref.kind == "web":
                if not ref.rid and key in rid_of:
                    ref.rid = rid_of[key]
                out.append(ref)
        return out

    def canonical(self, token: str) -> str:
        token = token.strip()
        if token in self.by_key:
            return token
        if token in self.rid_to_key:
            return self.rid_to_key[token]
        if not token.startswith("RID:") and f"RID:{token}" in self.rid_to_key:
            return self.rid_to_key[f"RID:{token}"]
        return token

    def lookup(self, token: str) -> Reference | None:
        key = self.canonical(token)
        ref = self.by_key.get(key)
        return ref if ref is not None else self._source_reference(key)

    def _source_reference(self, key: str) -> Reference | None:
        """A source-level marker (`source_marker`) of a source this index knows."""
        if key in self._source_refs:
            return self._source_refs[key]
        parsed = parse_kb_key(key)
        if parsed is None or not parsed.source_level or parsed.source_id not in self.sources:
            return None
        if self.locator_problem(key) is not None:
            # A page or slide the source does not have: the source is still cited (never
            # dropped), without the locator; `locator_problem` says what is wrong. Not cached:
            # a source added later (`add_unindexed_sources`) may still know the page.
            return Reference(key=key, kind="kb", source_path=self.sources[parsed.source_id], loc="",
                             source_id=parsed.source_id)
        ref = Reference(key=key, kind="kb", source_path=self.sources[parsed.source_id], loc=parsed.loc,
                        source_id=parsed.source_id)
        self._source_refs[key] = ref
        return ref

    def locator_problem(self, token: str) -> str | None:
        """For a source marker naming a page (slide) its source does not have, what is wrong
        (`"report.pdf page 400 (has 180 pages)"`); None for any other key. No side effects."""
        key = self.canonical(token)
        if key in self.by_key:
            return None
        parsed = parse_kb_key(key)
        if parsed is None or not parsed.source_level or parsed.source_id not in self.sources:
            return None
        if parsed.kind not in ("page", "slide"):
            return None
        extent = self.extents.get(parsed.source_id, {}).get(parsed.kind, 0)
        if 1 <= (parsed.number or 0) <= extent:
            return None
        has = f"has {extent} {parsed.kind}s" if extent else f"has no {parsed.kind}s"
        return f"{Path(self.sources[parsed.source_id]).name} {parsed.kind} {parsed.number} ({has})"

    def locator_problems(self, text: str) -> dict[str, str]:
        """`locator_problem` of every key `text` cites."""
        return {key: problem for key in cited_keys(text, self) if (problem := self.locator_problem(key))}

    def known(self, token: str) -> bool:
        return self.lookup(token) is not None


def add_unindexed_sources(index: CitationIndex, sources: dict[str, str], texts: Iterable[str]) -> None:
    """Make the `kb_` markers of KB sources no built index knows resolve:
    `sources` maps a KB source id to its path (relative to the KB root), and
    every chunk or source-level marker in `texts` naming one of them cites
    it, at the page or slide the key names. A source already in `index`
    keeps the index's own rules (a chunk key it does not have stays
    unresolved), so a preview over a built KB says what the build says."""
    added = {sid: path for sid, path in sources.items() if sid not in index.sources}
    for source_id, path in added.items():
        index.add_source(source_id, path)
    if not added:
        return
    for text in texts:
        for match in find_citations(text, index):
            for key in match.keys:
                parsed = parse_kb_key(index.canonical(key))
                if parsed is not None and parsed.source_id in added and key not in index.by_key:
                    index.add(Reference(key=key, kind="kb", source_path=added[parsed.source_id], loc=parsed.loc,
                                        source_id=parsed.source_id))


def _looks_like_key(token: str) -> bool:
    return token.startswith(KEY_PREFIXES)


def _split(body: str) -> list[str]:
    return [t.strip() for t in re.split(r"[,;]", body) if t.strip()]


@dataclass
class CitationMatch:
    start: int
    end: int
    keys: list[str]
    form: str  # bracket | cite | footnote


def find_citations(text: str, index: CitationIndex | None = None) -> list[CitationMatch]:
    """Citation markers outside code, in document order."""
    index = index or CitationIndex()
    out: list[CitationMatch] = []
    for seg_start, segment in _prose_segments(text):
        for match in _LATEX_CITE_RE.finditer(segment):
            keys = _split(match.group("body"))
            if keys:
                out.append(CitationMatch(seg_start + match.start(), seg_start + match.end(), keys, "cite"))
        for match in _FOOTNOTE_RE.finditer(segment):
            keys = [k for k in _split(match.group("body")) if _looks_like_key(k) or index.known(k)]
            if keys:
                out.append(CitationMatch(seg_start + match.start(), seg_start + match.end(), keys, "footnote"))
        for match in _BRACKET_RE.finditer(segment):
            keys = _split(match.group("body"))
            if keys and all(index.known(k) or _looks_like_key(k) for k in keys):
                out.append(CitationMatch(seg_start + match.start(), seg_start + match.end(), keys, "bracket"))
    out.sort(key=lambda m: m.start)
    # Drop matches nested in an earlier one (a bracket inside a \footnote).
    kept: list[CitationMatch] = []
    for match in out:
        if kept and match.start < kept[-1].end:
            continue
        kept.append(match)
    return kept


def merge_adjacent(text: str, matches: list[CitationMatch]) -> list[CitationMatch]:
    """Markers separated only by spaces (`[a] [b]`, one bracket per key as the
    section files store them) as one citation of several keys."""
    out: list[CitationMatch] = []
    for match in matches:
        if out and "\n" not in text[out[-1].end : match.start] and not text[out[-1].end : match.start].strip(" "):
            prev = out[-1]
            out[-1] = CitationMatch(prev.start, match.end, prev.keys + [k for k in match.keys if k not in prev.keys], prev.form)
        else:
            out.append(match)
    return out


def _prose_segments(text: str) -> Iterable[tuple[int, str]]:
    pos = 0
    for match in CODE_RE.finditer(text):
        if match.start() > pos:
            yield pos, text[pos : match.start()]
        pos = match.end()
    if pos < len(text):
        yield pos, text[pos:]


def cited_keys(text: str, index: CitationIndex | None = None) -> list[str]:
    index = index or CitationIndex()
    keys: list[str] = []
    for match in find_citations(text, index):
        for key in match.keys:
            canonical = index.canonical(key)
            if canonical not in keys:
                keys.append(canonical)
    return keys


class Numbering:
    """Document-wide reference numbers in order of first citation.

    `group` maps a canonical key to the unit that gets a number: the identity
    for books (one entry per cited passage, as the old engine did), the source
    document for papers (`document_group`), so several passages of one source
    share one bibliography entry."""

    def __init__(self, index: CitationIndex, group: "Callable[[str], str] | None" = None) -> None:
        self.index = index
        self.group = group or (lambda key: key)
        self.numbers: dict[str, int] = {}
        self.members: dict[str, list[str]] = {}  # group -> canonical keys cited
        self.unknown: dict[str, list[str]] = {}  # key -> node keys citing it

    def number(self, token: str, node_key: str | None = None) -> int:
        key = self.index.canonical(token)
        group = self.group(key)
        if group not in self.numbers:
            self.numbers[group] = len(self.numbers) + 1
        members = self.members.setdefault(group, [])
        if key not in members:
            members.append(key)
        if not self.index.known(key):
            self.unknown.setdefault(key, [])
            if node_key and node_key not in self.unknown[key]:
                self.unknown[key].append(node_key)
        return self.numbers[group]

    def ordered(self) -> list[tuple[int, str, Reference | None]]:
        """(number, group key, a representative reference) in number order."""
        out = []
        for group, n in sorted(self.numbers.items(), key=lambda kv: kv[1]):
            first = (self.members.get(group) or [group])[0]
            out.append((n, group, self.index.lookup(first)))
        return out


def document_group(index: CitationIndex) -> "Callable[[str], str]":
    """Group KB passages (and source-level markers) by their source document
    (`kb_<source_id>`)."""

    def group(key: str) -> str:
        ref = index.lookup(key)
        if ref is not None:
            source_id = ref.source_id
        else:  # an unknown RID still names its source
            source_id = _kb_source_id("", key)
        return f"kb_{source_id}" if source_id else key

    return group


Locator = tuple[str, int]  # ("page" | "slide", number)
_LOC_RE = re.compile(r"\b(page|slide) (\d+)\b")
_LOCATOR_LABELS = {  # kind -> (singular, plural)
    "en": {"page": ("p.", "pp."), "slide": ("slide", "slides")},
    "cs": {"page": ("s.", "s."), "slide": ("snímek", "snímky")},
    "sk": {"page": ("s.", "s."), "slide": ("snímka", "snímky")},
}


def locator_of(ref: Reference | None) -> Locator | None:
    """The page or slide a KB reference points at, from its `loc`
    (`"page 3, chunk 1"`, a source marker's `"page 3"`)."""
    if ref is None or ref.kind != "kb":
        return None
    match = _LOC_RE.match(ref.loc)
    return (match.group(1), int(match.group(2))) if match else None


def _number_list(numbers: list[int]) -> str:
    """`3, 7, 12`; consecutive runs as ranges (`3–5`)."""
    runs: list[list[int]] = []
    for n in sorted(set(numbers)):
        if runs and n == runs[-1][-1] + 1:
            runs[-1].append(n)
        else:
            runs.append([n])
    return ", ".join(str(run[0]) if len(run) == 1 else f"{run[0]}–{run[-1]}" for run in runs)


def format_locators(locators: Iterable[Locator], language: str = "en") -> str:
    """`p. 3`, `pp. 3, 7`, `slides 2–4` (pages first), "" for none."""
    labels = _LOCATOR_LABELS.get(language, _LOCATOR_LABELS["en"])
    by_kind: dict[str, list[int]] = {}
    for kind, number in locators:
        by_kind.setdefault(kind, []).append(number)
    parts = []
    for kind in ("page", "slide"):
        numbers = by_kind.get(kind)
        if numbers:
            singular, plural = labels[kind]
            parts.append(f"{singular if len(set(numbers)) == 1 else plural} {_number_list(numbers)}")
    return ", ".join(parts)


def group_locators(numbering: "Numbering", group: str) -> list[Locator]:
    found = (locator_of(numbering.index.lookup(key)) for key in numbering.members.get(group, []))
    return [loc for loc in found if loc is not None]


def resolve_numeric(text: str, numbering: Numbering, node_key: str | None = None, language: str | None = None) -> str:
    """Replace every citation marker with `[n]` / `[n, m]` (a footnote-form
    source becomes a plain bracket reference as well). With a `language`, the
    page or slide each KB key carries is kept as a locator: `[2, p. 3]`,
    `[2, pp. 3, 7]`, `[1, p. 3; 2]`."""
    # `[a] [b]` (one bracket per key in section files) reads as `[1, 2]`.
    matches = merge_adjacent(text, find_citations(text, numbering.index))
    if not matches:
        return text
    parts: list[str] = []
    pos = 0
    for match in matches:
        parts.append(text[pos : match.start])
        cited: dict[int, list[Locator]] = {}
        for key in match.keys:
            locators = cited.setdefault(numbering.number(key, node_key), [])
            loc = locator_of(numbering.index.lookup(key)) if language is not None else None
            if loc is not None and loc not in locators:
                locators.append(loc)
        if any(cited.values()):
            body = "; ".join(f"{n}, {format_locators(locs, language or 'en')}" if locs else str(n) for n, locs in cited.items())
        else:
            body = ", ".join(str(n) for n in cited)
        rendered = f"[{body}]"
        if match.form == "footnote" and parts and parts[-1] and not parts[-1].endswith((" ", "\n")):
            rendered = " " + rendered
        parts.append(rendered)
        pos = match.end
    parts.append(text[pos:])
    return "".join(parts)


REFERENCES_TITLE = {
    "cs": "Použitá literatura",
    "sk": "Použitá literatúra",
    "de": "Literaturverzeichnis",
    "pl": "Bibliografia",
    "fr": "Références",
    "es": "Referencias",
    "it": "Bibliografia",
}
_UNRESOLVED = {
    "cs": "Nedohledaný zdroj",
    "sk": "Nedohľadaný zdroj",
}
_LOCAL_SOURCE = {
    "cs": "lokální zdroj znalostní báze",
    "sk": "lokálny zdroj znalostnej bázy",
}


def references_title(language: str) -> str:
    return REFERENCES_TITLE.get(language, "References")


def format_reference(ref: Reference | None, key: str, language: str = "en", locators: str = "") -> str:
    if ref is None:
        label = _UNRESOLVED.get(language, "Unresolved reference")
        return f"{label}: `{key}`."
    if ref.kind == "web" or ref.url:
        authors = ", ".join(ref.authors) if ref.authors else ""
        bits = [b for b in (authors, ref.title or ref.url, ref.venue, ref.year) if b]
        text = ". ".join(bits)
        if ref.doi:
            text += f". doi:{ref.doi}"
        if ref.url:
            text += f". <{ref.url}>"
        return text.rstrip(".") + "."
    name = ref.file_name or ref.title or key
    loc = f", {locators}" if locators else ""
    local = _LOCAL_SOURCE.get(language, "local knowledge-base source")
    return f"*{name}*{loc} ({local})."


def bibliography_lines(numbering: Numbering, language: str) -> list[str]:
    """One entry per numbered unit; a KB entry lists the pages (slides) its
    cited keys point at: `[2] *report.pdf*, pp. 3, 7 (local knowledge-base source).`"""
    return [
        f"[{n}] {format_reference(ref, key, language, format_locators(group_locators(numbering, key), language))}"
        for n, key, ref in numbering.ordered()
    ]
