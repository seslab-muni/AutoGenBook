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

A cost is `None` when no request of the row reported one (the gateway prices
none); `unpriced` counts the runs and requests with tokens but no cost, so a sum
never pretends to be complete.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol


@dataclass
class UsageRecord:
    """One run or one copilot request, as read from where it is stored."""

    source: str  # "run" | "suggestion"
    user_id: uuid.UUID | None
    user_name: str | None
    project_id: uuid.UUID
    project_title: str
    tokens: int | None
    cost_usd: float | None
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
        tokens = r.tokens or 0
        if r.tokens and r.cost_usd is None:
            row.unpriced += 1
        if r.source == "run":
            row.runs += 1
            row.run_tokens += tokens
            row.run_cost_usd = _add(row.run_cost_usd, r.cost_usd)
            if r.own_key:
                row.own_key_runs += 1
                row.own_key_tokens += tokens
        else:
            row.suggestions += 1
            row.suggestion_tokens += tokens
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
