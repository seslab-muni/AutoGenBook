"""Table pictures rebuilt as real tables (issue #264, the owner's decision).

A picture the vision model classes as a table (`kind == "table"`) is
transcribed into rows by the vision model. A rebuilt table with one wrong cell
is worse than the picture of the right table, so the rows are kept only when
an independent check confirms every cell:

- "text": the source prints the table as text (a vector region of a PDF page
  with a text layer inside the table's box). Every word of the transcription must be among the
  words printed there, and the transcription must cover `TEXT_COVERAGE` of
  them (the box may also hold the table's title, which is left out).
- "models": a picture of a table (a scan, a screenshot, a rendered slide). A
  second vision model (`AUTOGENBOOK_TABLE_CHECK_MODEL`) transcribes it on its
  own and must return the same rows, cell for cell.

A table that fails its check, has no check available, or is too large to
rebuild faithfully (`MAX_ROWS`, `MAX_COLUMNS`, `MAX_CELL`) keeps its picture;
the reason is kept in `record.extra["table"]`. Results are cached by image
hash and models, like descriptions (a check model configured later tries again).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from engine.agents.models import TableTranscription
from engine.figures.types import FigureRecord
from engine.prompts import render
from engine.util.fs import atomic_write_json

if TYPE_CHECKING:
    from engine.figures.describe import FigureDescriber
    from engine.figures.mine import SourceFigures

PROMPT_ID = "figures/table"
TABLE_VERSION = "table-v3"  # bump when the prompt, the checks or the limits change meaning
MAX_ROWS = 16  # header included
MAX_COLUMNS = 6
MAX_CELL = 300  # characters
MIN_TEXT_WORDS = 8  # fewer words in the box: the table is a picture, not text
TEXT_COVERAGE = 0.8
_MAX_SIDE = 1600  # a table's small print needs more pixels than a description


@dataclass
class TableOutcome:
    rebuilt: dict[str, int] = field(default_factory=dict)  # check -> tables rebuilt
    pictures: dict[str, int] = field(default_factory=dict)  # reason -> tables kept as pictures

    def count(self, record: FigureRecord) -> None:
        if record.table:
            self.rebuilt[record.table_check] = self.rebuilt.get(record.table_check, 0) + 1
        else:
            reason = str(record.extra.get("table", "")).removeprefix("picture: ").split(" (", 1)[0] or "not tried"
            self.pictures[reason] = self.pictures.get(reason, 0) + 1


def normalise_rows(rows: list[list[str]]) -> list[list[str]]:
    """Cells as one line of NFKC text, empty rows dropped, rows padded to one width."""
    out = [[" ".join(unicodedata.normalize("NFKC", str(c)).split()) for c in row] for row in rows]
    out = [row for row in out if any(row)]
    width = max((len(row) for row in out), default=0)
    return [row + [""] * (width - len(row)) for row in out]


_QUOTES = str.maketrans({"‘": "'", "’": "'", "“": '"', "”": '"', "–": "-", "—": "-"})


def tokens(text: str) -> list[str]:
    """Words and numbers, case kept, for comparing a transcription with a text layer."""
    return re.findall(r"\w+", unicodedata.normalize("NFKC", text).translate(_QUOTES))


def merge_continuations(rows: list[list[str]]) -> list[list[str]]:
    """Rows whose first cell is empty joined to the row above, cell by cell: a
    cell's second line read as a row of its own (models differ in this)."""
    out: list[list[str]] = []
    for row in rows:
        if out and len(out) > 1 and not row[0] and len(row) == len(out[-1]):
            out[-1] = [" ".join(p for p in (above, below) if p) for above, below in zip(out[-1], row)]
        else:
            out.append(list(row))
    return out


def same_table(first: list[list[str]], second: list[list[str]]) -> list[list[str]] | None:
    """The rows two transcriptions agree on: equal as read, or equal once each
    cell's continuation lines are joined back (then the joined rows); None when
    they disagree. Tables with genuinely empty first cells read the same by
    both models are kept as read."""
    if first == second:
        return first
    joined = merge_continuations(first)
    return joined if joined == merge_continuations(second) else None


def too_large(rows: list[list[str]]) -> str:
    """Why `rows` cannot be rebuilt faithfully as a book table ("" when they can)."""
    if len(rows) < 2:
        return "not a table"
    if len(rows) > MAX_ROWS or len(rows[0]) > MAX_COLUMNS:
        return f"too large ({len(rows)} x {len(rows[0])})"
    if any(len(cell) > MAX_CELL for row in rows for cell in row):
        return "a cell too long"
    return ""


def agrees_with_text(rows: list[list[str]], words: list[str]) -> bool:
    """Every transcribed word is printed in the box, and the transcription covers
    `TEXT_COVERAGE` of what is printed there."""
    said = Counter(t for row in rows for cell in row for t in tokens(cell))
    printed = Counter(words)
    if not said or any(count > printed[word] for word, count in said.items()):
        return False
    return sum(said.values()) >= TEXT_COVERAGE * sum(printed.values())


def text_layer_words(source: Path, record: FigureRecord) -> list[str] | None:
    """The words a PDF prints inside the figure's box, or None when the box
    holds (almost) no text (a picture) or cannot be read."""
    if source.suffix.lower() != ".pdf" or record.locator != "page" or not record.number or not record.bbox:
        return None
    if record.origin != "vector":
        return None  # an embedded picture: words around it in its box are the page's prose, not its cells
    try:
        import pdfplumber

        with pdfplumber.open(str(source)) as pdf:
            if record.number > len(pdf.pages):
                return None
            page = pdf.pages[record.number - 1]
            try:
                if (page.rotation or 0) % 360:
                    return None  # the box is stored before /Rotate; pdfplumber reports after it
                x0, top, x1, bottom = record.bbox
                box = (max(0.0, x0), max(0.0, top), min(float(page.width), x1), min(float(page.height), bottom))
                text = page.crop(box).extract_text() or ""
            finally:
                page.close()
    except Exception:  # noqa: BLE001 - no text layer: the picture path decides
        return None
    words = tokens(text)
    return words if len(words) >= MIN_TEXT_WORDS else None


class TableRebuilder:
    """Rebuilds the table pictures of one source with a `FigureDescriber`'s
    client, key, budget and failure handling."""

    def __init__(self, describer: "FigureDescriber") -> None:
        self.describer = describer
        self.check_model = describer.llm.settings.table_check_model

    def _cache_path(self, record: FigureRecord, kind: str) -> Path | None:
        cache = self.describer.cache_dir
        if cache is None:
            return None
        models = f"{self.describer.model}+{self.check_model or ''}"
        key = hashlib.sha256(f"{TABLE_VERSION}:{kind}:{models}:{record.sha256}".encode()).hexdigest()[:40]
        return cache / f"figtable_{key}.json"

    async def _transcribe(self, record: FigureRecord, directory: Path, model: str | None) -> list[list[str]]:
        from engine.figures.describe import image_data_url

        messages = render(PROMPT_ID, {"caption": " ".join(p for p in (record.label, record.caption) if p) or "(none)"})
        url = image_data_url(directory / record.asset, max_side=_MAX_SIDE)
        for message in messages:
            if message["role"] == "user":
                message["content"] = [  # type: ignore[assignment]
                    {"type": "text", "text": message["content"]},
                    {"type": "image_url", "image_url": {"url": url}},
                ]
        settings = self.describer.llm.settings
        out = await self.describer.llm.structured(
            messages, TableTranscription, label="figures.table", role="vision", model=model, temperature=0.0,
            base_url=settings.vision_base_url, api_key=self.describer.api_key,
        )
        return normalise_rows(out.rows)

    async def _rebuild(self, record: FigureRecord, directory: Path, source: Path | None) -> tuple[list[list[str]], str]:
        """(rows, check) when the table is confirmed, else ([], "picture: <reason>")."""
        rows = await self._transcribe(record, directory, None)
        reason = too_large(rows)
        if reason:
            return [], f"picture: {reason}"
        words = text_layer_words(source, record) if source is not None else None
        if words is not None:
            return (rows, "text") if agrees_with_text(rows, words) else ([], "picture: disagrees with the text layer")
        if not self.check_model:
            return [], "picture: no check model"
        agreed = same_table(rows, await self._transcribe(record, directory, self.check_model))
        if agreed is None:
            return [], "picture: the check model read it differently"
        reason = too_large(agreed)
        return ([], f"picture: {reason}") if reason else (agreed, "models")

    async def rebuild(self, figures: "SourceFigures", source: Path | None) -> TableOutcome:
        """Rebuild every kept table picture of `figures` not rebuilt or tried yet.
        Never raises for a model, network or file failure: the picture stays."""
        outcome = TableOutcome()
        describer = self.describer
        todo = [r for r in figures.figures if not r.excluded and r.kind == "table" and not r.table]
        gate = asyncio.Semaphore(describer.concurrency)

        async def one(record: FigureRecord) -> None:
            path = self._cache_path(record, "rows")
            if path is not None and path.is_file():
                try:
                    cached = json.loads(path.read_text(encoding="utf-8"))
                    rows, check = cached["rows"], cached["check"]
                except (OSError, ValueError, KeyError):
                    rows, check = None, ""
                if rows is not None:
                    self._apply(record, rows, check)
                    return
            async with gate:
                if not describer.within_budget():
                    return
                try:
                    rows, check = await asyncio.wait_for(self._rebuild(record, figures.directory, source), describer.request_timeout_s)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001 - the picture stays; tried again next time
                    record.extra.pop("table", None)
                    describer.warn(f"{record.id}: table not rebuilt ({str(exc)[:160]})")
                    return
            if path is not None:
                try:
                    atomic_write_json(path, {"rows": rows, "check": check})
                except OSError:
                    pass  # a cache may only make rebuilding cheaper, never fail it
            self._apply(record, rows, check)

        await asyncio.gather(*(one(r) for r in todo))
        for record in figures.figures:
            if not record.excluded and record.kind == "table":
                outcome.count(record)
        return outcome

    @staticmethod
    def _apply(record: FigureRecord, rows: list[list[str]], check: str) -> None:
        if rows:
            record.table, record.table_check = rows, check
            record.extra.pop("table", None)
        else:
            record.table, record.table_check = [], ""
            record.extra["table"] = check or "picture"
