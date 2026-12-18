"""Late passes: the stages that rework a section text that already exists.

A leaf's draft creates its text; every later pass (review, revise, length,
the consistency patches, and any pass added later) may only improve it, never
lose it. Two things enforce that in one place each:

- `LeafText.offer` is the only way a pass replaces the text, and it refuses an
  empty candidate, so the current text stays.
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
        """Replace the text with `body` unless it is empty; True when taken."""
        if not body.strip():
            return False
        self.body = body
        if summary:
            self.summary = summary
        return True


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
