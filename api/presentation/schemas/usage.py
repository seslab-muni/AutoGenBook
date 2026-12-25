from __future__ import annotations

import uuid
from datetime import datetime

from api.application.usage import UsageReport as UsageReportDomain
from api.application.usage import UsageRow as UsageRowDomain
from api.presentation.schemas.common import BaseSchema


class UsageRow(BaseSchema):
    """One person's usage in one project over the period (issue #364). `runs*`:
    runs they started (`ownKey*`: those that ran on their own key, the rest on
    the deployment's); `suggestions*`: copilot requests they made. Costs are
    `null` when nothing in the row reported one; `unpriced` counts the runs and
    requests with tokens but no cost."""

    user_id: uuid.UUID | None
    user_name: str | None
    project_id: uuid.UUID
    project_title: str
    runs: int
    run_tokens: int
    run_cost_usd: float | None
    own_key_runs: int
    own_key_tokens: int
    own_key_cost_usd: float | None
    suggestions: int
    suggestion_tokens: int
    suggestion_cost_usd: float | None
    tokens: int
    cost_usd: float | None
    unpriced: int


class UsageReport(BaseSchema):
    """`since`/`until` echo the period asked for (`null`: open). `rows`: one per
    person and project, largest spend first. What the totals cover is in the rows'
    own fields: runs and copilot requests; nothing else is recorded."""

    since: datetime | None
    until: datetime | None
    rows: list[UsageRow]

    @classmethod
    def of(cls, report: UsageReportDomain) -> "UsageReport":
        return cls(since=report.since, until=report.until, rows=[_row(r) for r in report.rows])


def _row(row: UsageRowDomain) -> UsageRow:
    return UsageRow(
        user_id=row.user_id,
        user_name=row.user_name,
        project_id=row.project_id,
        project_title=row.project_title,
        runs=row.runs,
        run_tokens=row.run_tokens,
        run_cost_usd=row.run_cost_usd,
        own_key_runs=row.own_key_runs,
        own_key_tokens=row.own_key_tokens,
        own_key_cost_usd=row.own_key_cost_usd,
        suggestions=row.suggestions,
        suggestion_tokens=row.suggestion_tokens,
        suggestion_cost_usd=row.suggestion_cost_usd,
        tokens=row.tokens,
        cost_usd=row.cost_usd,
        unpriced=row.unpriced,
    )
