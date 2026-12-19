"""Stable KB identifiers, byte-for-byte the old engine's (`rag_kb.py`,
`autogenbook/retrieval/kb_citations.py`), because citations in existing
sections, the API's `ragCitations` and `kb_sources.json` consumers key on them:

- `source_id = <cleaned relpath, <= 48 chars>_<sha256(relpath)[:8]>`
- `rid       = RID:kb:<source_id>:<loc_key>:<j>` (loc_key `chunk`, `page_N`, `slide_N`)
- `cite_key  = kb_<source_id>_<loc_key>_<j>`
- `loc       = "chunk j"` | `"page N, chunk j"` | `"slide N, chunk j"`

A `source_id` always ends in `_<8 hex>`, so a `kb_` key parses without
knowing the KB: `kb_<source_id>[_<loc_key>[_<j>]]` (`parse_kb_key`). Without
the chunk index it names the source itself, optionally at a page or slide
(`source_marker`).
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, cast

LocKind = Literal["page", "slide", "chunk"]

_KB_KEY_RE = re.compile(
    r"kb_(?P<source_id>[a-z0-9_]+_[0-9a-f]{8})"
    r"(?:_(?:(?P<kind>page|slide)_(?P<number>\d+)|(?P<chunk>chunk))(?:_(?P<index>\d+))?)?"
)


def clean_key(text: str) -> str:
    return re.sub(r"[^a-zA-Z0-9]+", "_", text.strip().lower()).strip("_")


def sanitize_key(text: str) -> str:
    return clean_key(text) or "unknown"


def sanitize_loc(loc: str) -> str:
    return clean_key(loc) or "loc"


def source_id_from_path(path: Path, root: Path | None = None, max_len: int = 48) -> str:
    rel = path
    if root is not None:
        try:
            rel = path.relative_to(root)
        except ValueError:
            rel = path
    rel_str = rel.as_posix()
    base = clean_key(rel_str)
    if max_len > 0 and len(base) > max_len:
        base = base[:max_len].rstrip("_")
    digest = hashlib.sha256(rel_str.encode("utf-8", errors="ignore")).hexdigest()[:8]
    return f"{base or 'source'}_{digest}"


def make_rid(source_id: str, loc: str, index: int) -> str:
    return f"RID:kb:{source_id}:{sanitize_loc(loc)}:{index}"


def make_cite_key(source_id: str, loc: str, index: int) -> str:
    return f"kb_{source_id}_{sanitize_key(loc)}_{index}"


@dataclass(frozen=True)
class KbKey:
    """A parsed `kb_` key: the source, the locator kind (None: the whole
    source), its page/slide number, and the chunk index (None: a source-level
    marker rather than one retrieved passage)."""

    source_id: str
    kind: LocKind | None = None
    number: int | None = None
    index: int | None = None

    @property
    def source_level(self) -> bool:
        return self.index is None

    @property
    def loc(self) -> str:
        """The locator in `Chunk.loc` wording (`"page 3"`), "" without one."""
        return f"{self.kind} {self.number}" if self.kind in ("page", "slide") else ""


def parse_kb_key(key: str) -> KbKey | None:
    """`kb_<source_id>[_page_<n>|_slide_<n>|_chunk[_<j>]]`, or None for anything else."""
    match = _KB_KEY_RE.fullmatch(key.strip())
    if match is None:
        return None
    kind = cast("LocKind | None", match.group("kind") or match.group("chunk"))
    number = match.group("number")
    index = match.group("index")
    return KbKey(
        source_id=match.group("source_id"),
        kind=kind,
        number=int(number) if number is not None else None,
        index=int(index) if index is not None else None,
    )


def kb_source_of(token: str) -> str | None:
    """The KB `source_id` a citation token names: a `kb_` key or a KB RID
    (`RID:kb:<source_id>:<loc>:<j>`); None for anything else."""
    token = token.strip()
    if token.startswith("RID:kb:"):
        parts = token.split(":")
        return parts[2] if len(parts) >= 5 and parts[2] else None
    parsed = parse_kb_key(token)
    return parsed.source_id if parsed is not None else None


def source_marker(source_id: str, page: int | None = None, slide: int | None = None) -> str:
    """The citation marker for a source itself, optionally at a page or slide:
    `[kb_<source_id>]`, `[kb_<source_id>_page_<n>]`, `[kb_<source_id>_slide_<n>]`.

    This is THE seam for citing a KB source from code (a figure credit, a
    user-inserted citation) rather than through a retrieved chunk: write the
    marker into section Markdown and nothing else. It is a first-class
    citation everywhere - `CitationIndex.known()` accepts it when `source_id`
    is a KB source, the audit does not flag it, `invalid_citations` /
    `strip_citations` keep it (a page or slide must exist in the source:
    `kb_sources.json:sources` records each file's page/slide count), book numbering gives it its source's number
    (with the page as the in-text locator, `[2, p. 5]`), and the bibliography
    lists the page under that source. The API imports it like any other key.
    """
    if page is not None and slide is not None:
        raise ValueError("a source marker takes a page or a slide, not both")
    if page is not None:
        return f"[kb_{source_id}_page_{int(page)}]"
    if slide is not None:
        return f"[kb_{source_id}_slide_{int(slide)}]"
    return f"[kb_{source_id}]"


def page_key(source_path: str, loc: str) -> str:
    """`kb_sources.json:page_keys` key (old `kb_citations.kb_cite_key`: stem-based
    source id hashed on the full path, plus the loc label)."""
    stem = Path(source_path).stem or "source"
    base = clean_key(stem) or "ref"
    if len(base) > 48:
        base = base[:48].rstrip("_")
    digest = hashlib.sha256(source_path.encode("utf-8", errors="ignore")).hexdigest()[:8]
    source_id = f"{base}_{digest}" if base else f"source_{digest}"
    label = re.sub(r"\s+", " ", (loc or "").strip())
    return (clean_key(f"{source_id}_{label}") or "ref") if label else (clean_key(source_id) or "ref")
