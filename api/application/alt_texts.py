"""Text alternatives of the figures a book places (issue #459).

The engine drafts them (`--draft-alt-texts`, `engine/figures/alt.py`: the vision model sees the
picture, the caption the book prints and the paragraph that refers to it); the figure row keeps
the text and its state: `none`, `drafted` (the system's, nobody confirmed it) or `confirmed` (a
person confirmed it, corrected it or wrote it). `alt_drafted` says whether the system drafted it:
the statement of AI use declares those, and among them the ones people confirmed.

A run's draft never replaces a confirmed text unless that figure was asked for by itself. An
export writes the current texts to the run's `out/figure_alts.json`; a figure without one is
described by its caption, as before.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from api.core.errors import NotFound, ValidationFailed
from api.domain.models import OutlineNode, SourceFigure
from api.domain.outline import outline_order
from api.domain.ports import OutlineRepository, ProjectRepository
from engine.figures.alt import ALT_FILE, clean_alt, load_alts, save_alts, strip_markers
from engine.figures.markers import PLACEMENT_RE, REFERENCE_RE, clean_caption, code_spans, placements, referring_paragraph

MAX_ALT_CHARS = 600
# A sentence ends at . ! ? … before a capital letter - not after "e.g." / "např." (a lower-case
# word follows) nor after a short abbreviation such as "Fig." / "Obr." / "Dr." / "p.".
_ABBREVIATION = r"(?<!\b[A-Za-zÁ-ž]\.)(?<!\bFig\.)(?<!\bObr\.)(?<!\bTab\.)(?<!\bDr\.)(?<!\bMr\.)(?<!\bvs\.)(?<!\bcf\.)"
_SENTENCE_END = re.compile(rf"(?<=[.!?…]){_ABBREVIATION}\s+(?=[\"„“(\[]?[A-ZÁČĎÉĚÍŇÓŘŠŤÚŮÝŽ])")
_SENTINEL = "\u2063FIGREF\u2063"
AUTHORS_SOURCE = "authors"


@dataclass(frozen=True)
class PlacedFigure:
    """A figure the book places: where (the section), the caption the section prints, and the
    sentence of the book that refers to it (the context a reader of the alt text has)."""

    figure: SourceFigure
    node: OutlineNode
    caption: str
    sentence: str


def _referring_sentence(text: str, figure_key: str) -> str:
    """The sentence that first refers to the figure (by its own reference, not one whose key it
    prefixes), the book's markers removed and that reference drawn as `▣`."""
    paragraph = referring_paragraph(text, figure_key)
    if not paragraph:
        return ""
    spans = code_spans(paragraph) + [(m.start(), m.end()) for m in PLACEMENT_RE.finditer(paragraph)]
    match = next(
        (
            m for m in REFERENCE_RE.finditer(paragraph)
            if m.group("id") == figure_key and not any(a <= m.start() < b for a, b in spans)
        ),
        None,
    )
    if match is None:
        return ""
    marked = paragraph[: match.start()] + _SENTINEL + paragraph[match.end() :]
    sentence = next((s for s in _SENTENCE_END.split(marked) if _SENTINEL in s), "")
    sentence = strip_markers(sentence.replace(_SENTINEL, "[[FIGREF]]"))
    return re.sub(r"\(\s*\(▣\)\s*\)", "(▣)", sentence.replace("[[FIGREF]]", "(▣)"))


def placed_in(nodes: Sequence[OutlineNode]) -> list[tuple[str, OutlineNode, str, str]]:
    """(figure key, section, caption, referring sentence) of every figure the sections place, in
    book order, each once (its first placement); not in code, not under a deleted chapter."""
    live = {n.id: n for n in nodes if n.deleted_at is None}

    def attached(node: OutlineNode) -> bool:
        parent = node.parent_id
        while parent is not None:
            if parent not in live:
                return False
            parent = live[parent].parent_id
        return True

    ordered = outline_order([n for n in live.values() if attached(n)])
    parents = {n.parent_id for n in ordered if n.parent_id is not None}
    seen: set[str] = set()
    out: list[tuple[str, OutlineNode, str, str]] = []
    for node in ordered:
        if node.id in parents:
            continue
        text = node.content_markdown or ""
        for key, caption in placements(text):
            if key in seen:
                continue
            seen.add(key)
            out.append((key, node, clean_caption(caption), _referring_sentence(text, key)))
    return out


def printable(figure: SourceFigure | None) -> bool:
    """A figure an export prints as a picture (with a text alternative): live, kept, not a table."""
    return figure is not None and figure.deleted_at is None and not figure.excluded and not figure.table_rows


def alt_basis(figure: SourceFigure | None) -> str:
    """What a figure's text alternative is when a run is queued: the import writes a draft only
    over the same (issue #459, as `digest_bases`)."""
    if figure is None:
        return ""
    # In UTC: the API and the worker may read `timestamptz` in different session time zones.
    at = figure.alt_at.astimezone(timezone.utc).isoformat() if figure.alt_at else ""
    return f"{figure.alt_state}|{at}|{figure.alt_text or ''}"


class AltTextService:
    def __init__(self, figures: Any, outline: OutlineRepository, projects: ProjectRepository) -> None:
        self._figures = figures
        self._outline = outline
        self._projects = projects

    async def placed(self, project_id: uuid.UUID) -> list[PlacedFigure]:
        """The figures the book places, in book order, with their text alternatives."""
        if await self._projects.get(project_id) is None:
            raise NotFound(f"project {project_id} does not exist")
        out = []
        for key, node, caption, sentence in placed_in(await self._outline.list(project_id)):
            figure = await self._figures.get_by_key(project_id, key)
            if figure is not None and figure.deleted_at is None and not figure.excluded:
                out.append(PlacedFigure(figure, node, caption, sentence))
        return out

    async def save(
        self, project_id: uuid.UUID, figure_key: str, *, alt_text: str | None, confirmed: bool,
        author_id: uuid.UUID | None,
    ) -> SourceFigure:
        """A person's word on a figure's text alternative: a text (theirs, or the draft they keep)
        is `confirmed` when they confirm it, else stays `drafted`; an empty text is `none`."""
        if await self._projects.get(project_id) is None:
            raise NotFound(f"project {project_id} does not exist")
        figure = await self._figures.get_by_key(project_id, figure_key)
        if figure is None:
            raise NotFound(f"figure {figure_key} does not exist")
        # No text: the one there is (`{"confirmed": true}` confirms the draft); "" clears it.
        text = " ".join((figure.alt_text or "" if alt_text is None else alt_text).split())
        if len(text) > MAX_ALT_CHARS:
            raise ValidationFailed(f"a text alternative is at most {MAX_ALT_CHARS} characters")
        now = datetime.now(timezone.utc)
        changed = text != (figure.alt_text or "")
        if not changed and (not confirmed or figure.alt_state == "confirmed" or not text):
            return figure  # nothing to record: no confirmer for a save that confirmed nothing
        if not text:
            changes: dict[str, Any] = {"alt_text": None, "alt_state": "none", "alt_drafted": False, "alt_by": author_id, "alt_at": now}
        else:
            # Changing the words is a correction: a person's text from then on (still one the
            # system drafted first, unless there was none); keeping them is a confirmation.
            changes = {
                "alt_text": text,
                "alt_state": "confirmed" if confirmed or changed else figure.alt_state,
                "alt_drafted": figure.alt_drafted and bool((figure.alt_text or "").strip()),
                "alt_by": author_id, "alt_at": now,
            }
        return await self._figures.update_user_fields(figure.id, changes, now)


def write_alts_file(out_dir: Path, figures: Sequence[SourceFigure]) -> Path:
    """The authors' current text alternatives as `out/figure_alts.json`."""
    entries = {
        f.figure_key: {"alt": f.alt_text, "state": f.alt_state, "drafted": f.alt_drafted, "source": AUTHORS_SOURCE}
        for f in figures if (f.alt_text or "").strip() and f.alt_state != "none"
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    return save_alts(out_dir, entries)


@dataclass(frozen=True)
class AltImport:
    written: list[str]
    kept_confirmed: list[str]


async def import_alts(
    project_id: uuid.UUID, out_dir: Path, figures: Any, *, asked: Sequence[str],
    bases: Mapping[str, str] | None = None,
) -> AltImport:
    """The drafts a run wrote (`figure_alts.json` entries the API did not write) into the figures.
    A confirmed text is replaced only when that figure was asked for by itself (`asked`); a text a
    person changed (or cleared, or confirmed) after the run was queued (`bases`) is never replaced."""
    drafted = {k: v for k, v in load_alts(out_dir).items() if v.get("source") != AUTHORS_SOURCE}
    result = AltImport([], [])
    now = datetime.now(timezone.utc)
    for key, entry in drafted.items():
        figure = await figures.get_by_key(project_id, key)
        if figure is None:
            continue
        if bases is not None and (key not in bases or alt_basis(figure) != bases[key]):
            result.kept_confirmed.append(key)  # changed meanwhile: the person's word stands
            continue
        if figure.alt_state == "confirmed" and key not in asked:
            result.kept_confirmed.append(key)
            continue
        text = clean_alt(str(entry.get("alt") or ""))
        if not text:
            continue
        await figures.update_user_fields(
            figure.id, {"alt_text": text, "alt_state": "drafted", "alt_drafted": True, "alt_by": None, "alt_at": now}, now,
        )
        result.written.append(key)
    return result


__all__ = [
    "ALT_FILE", "AltImport", "AltTextService", "PlacedFigure", "alt_basis", "import_alts", "placed_in", "printable",
    "write_alts_file",
]
