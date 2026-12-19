"""Lease rules shared by the worker's queues (`runs`, `source_jobs`).

A claim leases a row (`status = running`, `locked_by`, `heartbeat_at`) and
counts an attempt (`attempts + 1`). Every later write by the leasing worker is
a compare-and-set on the lease (`held`), so a worker that lost its lease
cannot overwrite the row. A graceful hand-back (worker shutdown) refunds the
attempt (`refunded_attempts`). A row whose heartbeat is older than the stale
window lost its worker (`stale`): that attempt stays used, and the row is
claimed again only while `api.domain.models.attempts_left` allows it.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

import sqlalchemy as sa
from sqlalchemy.sql.elements import ColumnElement


def held(model: Any, row_id: uuid.UUID, worker_id: str, running: Any) -> tuple[ColumnElement[bool], ...]:
    """The row is still `running` under this worker's lease."""
    return (model.id == row_id, model.status == running, model.locked_by == worker_id)


def stale_cutoff(older_than_s: float, now: datetime | None = None) -> datetime:
    return (now or datetime.now(timezone.utc)) - timedelta(seconds=older_than_s)


def stale(model: Any, running: Any, cutoff: Any) -> tuple[ColumnElement[bool], ...]:
    """The row is `running` but its worker stopped renewing the lease before
    `cutoff` (a datetime, or a database-clock expression). Repeat it in the
    guarded UPDATE, not only in the SELECT that found the row, so a
    heartbeat landing in between keeps the lease."""
    return (model.status == running, model.heartbeat_at < cutoff)


def refunded_attempts(model: Any) -> ColumnElement[int]:
    """`attempts - 1`, never below zero (rows claimed before attempts were
    counted hold 0)."""
    return sa.case((model.attempts > 0, model.attempts - 1), else_=0)
