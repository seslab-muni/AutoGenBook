"""Table pictures rebuilt as real tables (issue #264, the owner's decision).

A picture the vision model classes as a table (`kind == "table"`) is
transcribed into rows by the vision model. A rebuilt table with one wrong cell
is worse than the picture of the right table, so the rows are kept only when an independent reading confirms every cell:
a second vision model (`AUTOGENBOOK_TABLE_CHECK_MODEL`) transcribes the
picture on its own and must return the same rows, cell for cell. One model
reading a cell's second line as a row of its own is no disagreement (the
continuation rows are joined), unless that would join two numbers into one cell.

Cells are compared as content (issue #333): quote and dash variants, a leading
bullet, a hyphen or slash broken across lines and digit groups set apart by
spaces are no disagreement; a comma or dot in a number always is (`1,000` is
one thousand or one, depending on the language). The first model's text is
printed. A first row that is the table's caption ("Table A. ...") is text
outside the table, as the prompt defines it, and printed as the table's
caption anyway: it is left out of both readings, whichever model read it. A
note under a table is not: it may explain the cells (what italics mean).

A table without a check model, one the two readings disagree on, one too
large to rebuild faithfully (`MAX_ROWS`, `MAX_COLUMNS`, `MAX_CELL`) and one
with TeX math (a table cell prints it as its source) keeps its picture; the
reason is kept in `record.extra["table"]`. Each reading is cached by image
hash and model, like descriptions (a check model configured later reads it
then); the checks are not part of the cache key, so changing them costs no
new reading. A comparison with the PDF's text layer was tried and left out
(review of #282): a bag of words cannot tell cells swapped between rows, and
the measured sources' vector tables were all too large to rebuild anyway.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import unicodedata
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
READING_VERSION = "table-v4"  # keys the cached readings: bump when the prompt or the reading's form changes
MAX_ROWS = 16  # header included
MAX_COLUMNS = 6
MAX_CELL = 500  # characters, about 80 words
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


# A list bullet before a cell's text. Not ✓, ●, ○, ■: in a comparison table those are the values.
_LEADING_BULLET_RE = re.compile(r"^[•◦▪▫‣⁃]\s+(?=\S)")


def normalise_rows(rows: list[list[str]]) -> list[list[str]]:
    """Cells as one line of NFKC text, empty rows dropped, rows padded to one width."""
    out = [[" ".join(unicodedata.normalize("NFKC", str(c)).split()) for c in row] for row in rows]
    out = [row for row in out if any(row)]
    width = max((len(row) for row in out), default=0)
    return [row + [""] * (width - len(row)) for row in out]


_QUOTES = str.maketrans({q: '"' for q in "“”„‟″«»"} | {q: "'" for q in "‘’‚‛′`"})
_DASH_RE = re.compile(r"[‐-―−]")  # hyphens, en/em dashes, the minus sign
_BROKEN_RE = re.compile(r"(?<=[^\W\d])-\s+(?=[^\W\d])|\s*/\s*")  # "TOUCH- SCREENS", "Products/ Services"
# One number written in digit groups ("10 500"; NFKC made a no-break space a space): a whole token
# only, never after a decimal point ("0.5 100" stays two values).
_DIGIT_GROUP_RE = re.compile(r"(?<![\d.,])\d{1,3}(?: \d{3})+(?![\d.,])")


def cell_key(cell: str) -> str:
    """A cell as content: what two careful readings of one printed cell must
    share. Typographic variants fold together; a comma or dot in a number
    never does."""
    text = _LEADING_BULLET_RE.sub("", _DASH_RE.sub("-", cell.translate(_QUOTES)))
    text = _BROKEN_RE.sub(lambda m: "-" if "-" in m.group(0) else "/", text)
    return _DIGIT_GROUP_RE.sub(lambda m: m.group(0).replace(" ", ""), text)


def _keys(rows: list[list[str]]) -> list[list[str]]:
    return [[cell_key(c) for c in row] for row in rows]


_CAPTION_ROW_RE = re.compile(
    r"^(?i:table|tab\.|tabulka|tabuľka|tabelle|tableau|tabla|tabella|tabela|exhibit)\s+(?:\d+(?:\.\d+)*[A-Za-z]?|[IVXLC]+|[A-Z])(?=[\s.:]|$)"
)


def _lone_cell(row: list[str]) -> str:
    """The text of a row whose only filled cell is its first (a full-width row), else ""."""
    return row[0] if row and row[0] and not any(row[1:]) else ""


def outside_rows_removed(rows: list[list[str]]) -> list[list[str]]:
    """`rows` without a first row that is the table's caption ("Table A. ...")."""
    return rows[1:] if rows and _CAPTION_ROW_RE.match(_lone_cell(rows[0])) else rows


_NUMBER_RE = re.compile(r"\d")


def merge_continuations(rows: list[list[str]]) -> list[list[str]] | None:
    """Rows whose first cell is empty joined to the row above, cell by cell: a
    cell's second line read as a row of its own (models differ in this). None
    when a join would put two numbers into one cell: then the rows are real."""
    out: list[list[str]] = []
    for row in rows:
        if out and len(out) > 1 and not row[0] and len(row) == len(out[-1]):
            if any(_NUMBER_RE.search(a) and _NUMBER_RE.search(b) for a, b in zip(out[-1], row)):
                return None
            out[-1] = [" ".join(p for p in (above, below) if p) for above, below in zip(out[-1], row)]
        else:
            out.append(list(row))
    return out


def same_table(first: list[list[str]], second: list[list[str]]) -> list[list[str]] | None:
    """The rows two transcriptions agree on, as the first one reads them: cell
    for cell the same content (`cell_key`) once the text outside the table is
    left out of both (`outside_rows_removed`), as read or once each cell's
    continuation lines are joined back (then the joined rows); None when they
    disagree. Tables with genuinely empty first cells read the same by both
    models are kept as read."""
    first, second = outside_rows_removed(first), outside_rows_removed(second)
    if _keys(first) == _keys(second):
        return first
    joined, other = merge_continuations(first), merge_continuations(second)
    return joined if joined is not None and other is not None and _keys(joined) == _keys(other) else None


def difference(first: list[list[str]], second: list[list[str]]) -> str:
    """Where two readings differ, for the reason a picture is kept."""
    first, second = outside_rows_removed(first), outside_rows_removed(second)
    if len(first) != len(second):
        return f"rows {len(first)} vs {len(second)}"
    width = (len(first[0]) if first else 0, len(second[0]) if second else 0)
    if width[0] != width[1]:
        return f"columns {width[0]} vs {width[1]}"
    cells = [(a, b) for row_a, row_b in zip(_keys(first), _keys(second)) for a, b in zip(row_a, row_b)]
    return f"{sum(a != b for a, b in cells)} of {len(cells)} cells"


# TeX math as a model writes it (pandoc's `$...$` rule, so "$5 and $10" is none) or a TeX command.
_MATH_RE = re.compile(r"(?<![\\$])\$(?=\S)[^$\n]*?(?<=\S)\$(?!\d)|\\[A-Za-z]{2,}|\\[(\[]|[\^_]\{")


def too_large(rows: list[list[str]]) -> str:
    """Why `rows` cannot be rebuilt faithfully as a book table ("" when they can)."""
    if len(rows) < 2:
        return "not a table"
    if len(rows) > MAX_ROWS or len(rows[0]) > MAX_COLUMNS:
        return f"too large ({len(rows)} x {len(rows[0])})"
    if any(len(cell) > MAX_CELL for row in rows for cell in row):
        return "a cell too long"
    if any(_MATH_RE.search(cell) for row in rows for cell in row):
        return "math"  # a table cell would print the formula's TeX source
    return ""


class TableRebuilder:
    """Rebuilds the table pictures of one source with a `FigureDescriber`'s
    client, key, budget and failure handling."""

    def __init__(self, describer: "FigureDescriber") -> None:
        self.describer = describer
        check = describer.llm.settings.table_check_model
        # The same model is no second reading (at temperature 0 it reads the same, and the cache would answer).
        self.check_model = check if check and check != describer.model else None

    def _cache_path(self, record: FigureRecord, model: str) -> Path | None:
        cache = self.describer.cache_dir
        if cache is None:
            return None
        key = hashlib.sha256(f"{READING_VERSION}:{model}:{record.sha256}".encode()).hexdigest()[:40]
        return cache / f"figtable_{key}.json"

    async def _reading(self, record: FigureRecord, directory: Path, model: str) -> list[list[str]]:
        """`model`'s transcription of the picture, cached; each request bounded
        on its own by the describer's request timeout."""
        path = self._cache_path(record, model)
        if path is not None and path.is_file():
            try:
                # Normalised again: a reading cached before `normalise_rows` changed reads as a new one would.
                return normalise_rows([list(map(str, row)) for row in json.loads(path.read_text(encoding="utf-8"))["rows"]])
            except (OSError, ValueError, KeyError, TypeError):
                pass
        rows = await asyncio.wait_for(self._transcribe(record, directory, model), self.describer.request_timeout_s)
        if path is not None:
            try:
                atomic_write_json(path, {"rows": rows})
            except OSError:
                pass  # a cache may only make rebuilding cheaper, never fail it
        return rows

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

    async def _rebuild(self, record: FigureRecord, directory: Path) -> tuple[list[list[str]], str]:
        """(rows, "models") when the two readings agree, else ([], "picture: <reason>")."""
        rows = await self._reading(record, directory, self.describer.model)
        reason = too_large(outside_rows_removed(rows))
        if reason:
            return [], f"picture: {reason}"
        if not self.check_model:
            return [], "picture: no check model"
        second = await self._reading(record, directory, self.check_model)
        agreed = same_table(rows, second)
        if agreed is None:
            return [], f"picture: the check model read it differently ({difference(rows, second)})"
        reason = too_large(agreed)
        return ([], f"picture: {reason}") if reason else (agreed, "models")

    async def rebuild(self, figures: "SourceFigures") -> TableOutcome:
        """Rebuild every kept table picture of `figures` not rebuilt or tried yet.
        Never raises for a model, network or file failure: the picture stays."""
        outcome = TableOutcome()
        describer = self.describer
        todo = [r for r in figures.figures if not r.excluded and r.kind == "table" and not r.table]
        gate = asyncio.Semaphore(describer.concurrency)

        async def one(record: FigureRecord) -> None:
            async with gate:
                if not describer.within_budget():
                    return
                try:
                    rows, check = await self._rebuild(record, figures.directory)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001 - the picture stays; tried again next time
                    record.extra.pop("table", None)
                    describer.warn(f"{record.id}: table not rebuilt ({str(exc)[:160]})")
                    return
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
