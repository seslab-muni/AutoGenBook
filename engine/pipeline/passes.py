"""Late passes: the stages that rework a section text that already exists.

A leaf's draft creates its text; every later pass (review, revise, length,
the consistency patches, and any pass added later) may only improve it, never
lose it. Two things enforce that in one place each:

- `LeafText.offer` is the only way a pass replaces the text, and it refuses an
  empty candidate, so the current text stays. It also refuses a candidate that
  changes or drops a Markdown table of the current text (issue #264): a table's
  cells come from a source and no pass may alter one; the targeted revision
  masks them, and a whole rewrite, a length or a consistency pass that touches
  one is not taken.
- `run_pass` runs every late pass. When the pass fails for any reason (a
  throttled endpoint past the retry budget, a 502, a timeout, a reply that
  does not validate) the text keeps the last version the pass accepted - or
  the one it started from - and the pass is recorded as skipped. Only
  cancellation and an error the caller wants to stop the run (`reraise`,
  e.g. `--fail-fast-schema`) propagate.

So a section ends up without text only when its draft failed.
"""

from __future__ import annotations

import asyncio
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable


@dataclass
class LeafText:
    """A leaf's text and what travels with it between stages (the stage
    files of `WorkStore` hold `to_work()`)."""

    body: str
    summary: str = ""
    key_terms: list[str] = field(default_factory=list)
    context: str = ""
    review: dict[str, Any] | None = None
    rounds: int = 0
    skipped: list[str] = field(default_factory=list)  # passes that failed and were left out

    @classmethod
    def from_work(cls, data: dict[str, Any]) -> "LeafText":
        return cls(
            body=str(data.get("body") or ""),
            summary=str(data.get("summary") or ""),
            key_terms=[str(t) for t in data.get("key_terms") or []],
            context=str(data.get("context") or ""),
            review=data.get("review") if isinstance(data.get("review"), dict) else None,
            rounds=int(data.get("rounds") or 0),
            skipped=[str(p) for p in data.get("skipped") or []],
        )

    def to_work(self) -> dict[str, Any]:
        return {
            "body": self.body, "summary": self.summary, "key_terms": self.key_terms, "context": self.context,
            "review": self.review, "rounds": self.rounds, "skipped": self.skipped,
        }

    def offer(self, body: str, summary: str | None = None) -> bool:
        """Replace the text with `body` unless it is empty or changes one of the
        text's Markdown tables; True when taken."""
        if not body.strip() or not keeps_tables(self.body, body):
            return False
        self.body = body
        if summary:
            self.summary = summary
        return True


_FENCE_RE = re.compile(r"^\s*(```|~~~)")
_QUOTE_RE = re.compile(r"^\s*(?:>\s?)+")
_ALIGN_CELL_RE = re.compile(r"^:?-+:?$")
_PIPE_RE = re.compile(r"(?<!\\)\|")


def _table_row(line: str) -> tuple[str, ...] | None:
    """A pipe-table line's cells, stripped (None for the alignment row)."""
    cells = [" ".join(c.split()) for c in _PIPE_RE.split(line.strip())]
    if cells and not cells[0]:
        cells = cells[1:]
    if cells and not cells[-1]:
        cells = cells[:-1]
    if cells and all(_ALIGN_CELL_RE.match(c) for c in cells):
        return None
    return tuple(cells)


def markdown_tables(text: str) -> list[tuple[tuple[str, ...], ...]]:
    """The pipe tables of `text` outside code fences (in block quotes too), as
    their rows of cells: spacing, outer pipes and the alignment row are no part
    of a table's content."""
    tables: list[tuple[tuple[str, ...], ...]] = []
    current: list[str] = []
    fenced = False
    for raw in text.splitlines() + [""]:
        line = _QUOTE_RE.sub("", raw)
        if _FENCE_RE.match(line):
            fenced = not fenced
        if not fenced and line.lstrip().startswith("|"):
            current.append(line)
            continue
        if len(current) >= 2:
            tables.append(tuple(row for row in map(_table_row, current) if row is not None))
        current = []
    return tables


def keeps_tables(before: str, after: str) -> bool:
    """Every table of `before` is in `after` with the same cells."""
    return not (Counter(markdown_tables(before)) - Counter(markdown_tables(after)))


async def run_pass(
    name: str,
    text: LeafText,
    apply: Callable[[LeafText], Awaitable[None]],
    *,
    reraise: Callable[[BaseException], bool] = lambda _exc: False,
) -> BaseException | None:
    """Run the late pass `name` over `text` (changed in place through
    `offer`). Returns the error when the pass failed; `text` then holds the
    last version the pass accepted and lists the pass in `skipped`."""
    try:
        await apply(text)
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 - any failure of an optional pass keeps the text
        if reraise(exc):
            raise
        if name not in text.skipped:
            text.skipped.append(name)
        return exc
    return None
