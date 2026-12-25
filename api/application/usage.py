"""What models consumed, per person and per project (issue #364).

Only what is stored already is counted - no new tracking of people:

- **Runs** (full, regenerate, export, outline proposals): `runs.total_tokens` and
  `runs.total_cost_usd` (the engine's ledger of every model request of the run,
  the citation check inside it included), counted for `runs.started_by` - whoever
  starts something pays. A run ran on its starter's own key when its events say so
  (`llmKeySource: "user"`, written when the run started); otherwise on the
  deployment's key. Dated by when it finished (else started, else was queued).
- **Copilot requests** (revisions, rewrites, proofreads): the usage the engine
  reported, stored on the suggestion (`payload.usage`), counted for its author.
  Which key one used is not recorded. Dated by when it was asked.

Not recorded, so not counted: the source jobs' model calls (bibliographic
records, figure descriptions, locators) and the book search's embeddings.

A cost is `None` when nothing in the row reported one (the e-INFRA gateway prices
nothing); `unpriced` counts the runs and requests with tokens but no cost at all.
A run some of whose requests were priced has a cost that leaves the unpriced ones
out (the engine's ledger sums what was priced) and is not counted as unpriced.
A run requeued after a lost worker keeps the totals of its last attempt only.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol


@dataclass
class UsageRecord:
    """`count` runs (on the starter's own key or not) or copilot requests of one
    person in one project, summed where they are stored."""

    source: str  # "run" | "suggestion"
    user_id: uuid.UUID | None
    user_name: str | None
    project_id: uuid.UUID
    project_title: str
    count: int
    tokens: int
    cost_usd: float | None
    unpriced: int = 0
    own_key: bool = False


@dataclass
class UsageRow:
    """One person's usage in one project over the period."""

    user_id: uuid.UUID | None
    user_name: str | None
    project_id: uuid.UUID
    project_title: str
    runs: int = 0
    run_tokens: int = 0
    run_cost_usd: float | None = None
    own_key_runs: int = 0
    own_key_tokens: int = 0
    own_key_cost_usd: float | None = None
    suggestions: int = 0
    suggestion_tokens: int = 0
    suggestion_cost_usd: float | None = None
    unpriced: int = 0

    @property
    def tokens(self) -> int:
        return self.run_tokens + self.suggestion_tokens

    @property
    def cost_usd(self) -> float | None:
        known = [c for c in (self.run_cost_usd, self.suggestion_cost_usd) if c is not None]
        return round(sum(known), 6) if known else None


@dataclass
class UsageReport:
    since: datetime | None
    until: datetime | None
    rows: list[UsageRow] = field(default_factory=list)


class UsageRepository(Protocol):
    async def records(
        self,
        *,
        since: datetime | None,
        until: datetime | None,
        user_id: uuid.UUID | None = None,
        project_id: uuid.UUID | None = None,
    ) -> list[UsageRecord]: ...


def _add(total: float | None, value: float | None) -> float | None:
    if value is None:
        return total
    return round((total or 0.0) + value, 6)


def aggregate(records: list[UsageRecord]) -> list[UsageRow]:
    """One row per (person, project), largest spend first."""
    rows: dict[tuple[Any, Any], UsageRow] = {}
    for r in records:
        row = rows.setdefault(
            (r.user_id, r.project_id),
            UsageRow(
                user_id=r.user_id,
                user_name=r.user_name,
                project_id=r.project_id,
                project_title=r.project_title,
            ),
        )
        row.unpriced += r.unpriced
        if r.source == "run":
            row.runs += r.count
            row.run_tokens += r.tokens
            row.run_cost_usd = _add(row.run_cost_usd, r.cost_usd)
            if r.own_key:
                row.own_key_runs += r.count
                row.own_key_tokens += r.tokens
                row.own_key_cost_usd = _add(row.own_key_cost_usd, r.cost_usd)
        else:
            row.suggestions += r.count
            row.suggestion_tokens += r.tokens
            row.suggestion_cost_usd = _add(row.suggestion_cost_usd, r.cost_usd)
    return sorted(
        rows.values(),
        key=lambda row: (-(row.cost_usd or 0.0), -row.tokens, row.project_title, row.user_name or ""),
    )


class UsageService:
    def __init__(self, repository: UsageRepository) -> None:
        self._repository = repository

    async def report(
        self,
        *,
        since: datetime | None,
        until: datetime | None,
        user_id: uuid.UUID | None = None,
        project_id: uuid.UUID | None = None,
    ) -> UsageReport:
        records = await self._repository.records(
            since=since, until=until, user_id=user_id, project_id=project_id
        )
        return UsageReport(since=since, until=until, rows=aggregate(records))
