"""Postgres-backed `RunQueue`: `claim` atomically hands one queued run to a
worker via `SELECT ... FOR UPDATE SKIP LOCKED`, so multiple `worker`
containers can poll the same `runs` table without double-claiming a row or
blocking each other on locked-but-uninteresting rows.

Lease and attempt rules are the ones every worker queue shares
(`api.infrastructure.queue.lease`): a claim counts an attempt, `release`
refunds it, a stale heartbeat leaves it used. `requeue_stale` always requeues;
the next claim of a run that used up `RUN_MAX_ATTEMPTS` is failed by
`GenerationService.execute` (issue #179), which owns a failed run's side
effects (rolling a regenerated section back, the terminal "done" event).

`FOR UPDATE SKIP LOCKED` is Postgres-only; the sqlite test suite (`api`'s
unit tests run against `sqlite+aiosqlite://`, see `tests/api/conftest.py`)
has no row locking at all, so `claim` only applies it when the bound engine
actually is Postgres. The `WHERE status = 'queued'` re-check on the UPDATE
still makes a claim safe even without the lock (just not safe under real
concurrency, which is why the two-worker race test requires Postgres).
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from api.domain.models import Run, RunKind, RunStatus
from api.infrastructure.cli.book_command import OUT_DIRNAME
from api.infrastructure.db.models import RunEventRecord, RunRecord
from api.infrastructure.db.run_repository import run_to_domain
from api.infrastructure.queue.lease import refunded_attempts, stale, stale_cutoff

_STRUCTURE_GRAPH_FILENAME = "structure_graph.json"


def _dialect_name(session: AsyncSession) -> str:
    bind = session.bind
    dialect = getattr(bind, "dialect", None)
    return dialect.name if dialect is not None else "postgresql"


class SqlAlchemyRunQueue:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def claim(self, worker_id: str) -> Run | None:
        # Issue #134: skip a queued run whose project already has a
        # `running` run - "one running run per project" is a *lane* gate,
        # not "only the oldest run overall", so a project mid-run never
        # blocks every *other* project's queued runs from being claimed.
        # `NOT IN (SELECT ... WHERE status = 'running')` is logically the
        # same uncorrelated-per-row filter as a `NOT EXISTS` correlated on
        # `project_id` here (never `NULL`), and - unlike a correlated
        # `EXISTS` on the same table - is never itself covered by this
        # statement's own `FOR UPDATE`, so it can't self-lock.
        running_project_ids = select(RunRecord.project_id).where(
            RunRecord.status == RunStatus.running
        )
        candidate_stmt = (
            select(RunRecord.id)
            .where(
                RunRecord.status == RunStatus.queued,
                RunRecord.project_id.not_in(running_project_ids),
            )
            # A `plan` run (issue #185) is an author waiting for a proposal:
            # it goes before longer work queued earlier by other projects.
            .order_by((RunRecord.kind != RunKind.plan), RunRecord.queued_at)
            .limit(1)
        )
        if _dialect_name(self._session) == "postgresql":
            candidate_stmt = candidate_stmt.with_for_update(skip_locked=True)

        candidate_id = await self._session.scalar(candidate_stmt)
        if candidate_id is None:
            return None

        now = datetime.now(timezone.utc)
        try:
            result = await self._session.execute(
                update(RunRecord)
                .where(RunRecord.id == candidate_id, RunRecord.status == RunStatus.queued)
                .values(
                    status=RunStatus.running,
                    locked_by=worker_id,
                    started_at=now,
                    heartbeat_at=now,
                    attempts=RunRecord.attempts + 1,
                )
            )
            await self._session.commit()
        except IntegrityError:
            # Two slots can still pass the NOT-IN gate above for two queued
            # runs of the *same* project in the same instant (only possible
            # under real concurrency, i.e. Postgres) - the second `UPDATE`
            # here then violates `uq_runs_project_running`. Roll back and
            # return `None` so this slot just retries on its next poll; the
            # winner already committed its own claim.
            await self._session.rollback()
            return None
        if result.rowcount == 0:
            # Lost the race to another worker between the SELECT and UPDATE
            # (only possible without SKIP LOCKED, i.e. on sqlite in tests).
            return None

        record = await self._session.get(RunRecord, candidate_id)
        if record is None:
            # Should be unreachable - the UPDATE above just wrote this row in
            # this same transaction - but this runs in the worker loop, not
            # behind an HTTP router, so there's no exception handler to turn
            # an `AssertionError` into a clean response. Treat a vanished row
            # the same as any other failed claim (the caller already handles
            # `None` as "nothing claimed this cycle") instead of raising into
            # an unhandled crash the worker slot has no reason to catch
            # (issue #62).
            return None
        return run_to_domain(record)

    async def heartbeat(self, run_id: uuid.UUID, worker_id: str | None = None) -> bool:
        """Refresh `heartbeat_at`, but only while the row is still `running`
        and (when `worker_id` is given) still locked by that worker - a
        compare-and-set rather than an unconditional write, so a worker that
        `requeue_stale` already reassigned to someone else notices (via the
        `False` return) and stops instead of continuing to "renew" a lease
        it no longer holds (issue #52). `worker_id` is optional only so
        callers that don't track a lease at all (tests driving
        `GenerationService` directly against an unclaimed run) keep their
        previous unconditional-while-running behavior."""
        conditions = [RunRecord.id == run_id, RunRecord.status == RunStatus.running]
        if worker_id is not None:
            conditions.append(RunRecord.locked_by == worker_id)
        result = await self._session.execute(
            update(RunRecord)
            .where(*conditions)
            .values(heartbeat_at=datetime.now(timezone.utc))
        )
        await self._session.commit()
        return (result.rowcount or 0) > 0

    async def release(
        self,
        run_id: uuid.UUID,
        worker_id: str | None = None,
        *,
        options: dict[str, Any] | None = None,
        note: tuple[str, str, str] | None = None,
    ) -> bool:
        """Hand a claimed-but-not-finished run back to the queue (e.g. a
        worker shutting down mid-run, `GenerationService._release_for_
        shutdown`) - guarded the same way `heartbeat` is, by `worker_id`,
        so a worker that already lost its lease can't hand a *different*
        worker's in-progress run back to `queued` out from under it.
        `options`, if given, replaces the run's stored `RunOptions` (e.g.
        flipping `resume=True` before requeuing a `full` run whose work
        directory already has a `structure_graph.json`, so the retry
        doesn't regenerate every section from scratch). The attempt the
        claim counted is refunded: an interrupted run did not fail.
        `note` (`level, stage, message`) is appended to the run's events in
        the same transaction, only when the hand-back succeeds - before the
        next claim numbers its events from the highest `seq`."""
        conditions = [RunRecord.id == run_id, RunRecord.status == RunStatus.running]
        if worker_id is not None:
            conditions.append(RunRecord.locked_by == worker_id)
        values: dict[str, Any] = dict(
            status=RunStatus.queued,
            locked_by=None,
            started_at=None,
            heartbeat_at=None,
            attempts=refunded_attempts(RunRecord),
        )
        if options is not None:
            values["options"] = options
        result = await self._session.execute(update(RunRecord).where(*conditions).values(**values))
        released = (result.rowcount or 0) > 0
        if released and note is not None:
            level, stage, message = note
            last_seq = await self._session.scalar(
                select(func.max(RunEventRecord.seq)).where(RunEventRecord.run_id == run_id)
            )
            self._session.add(
                RunEventRecord(
                    run_id=run_id,
                    seq=(last_seq or 0) + 1,
                    ts=datetime.now(timezone.utc),
                    level=level,
                    stage=stage,
                    message=message,
                    payload={},
                )
            )
        await self._session.commit()
        return released

    async def requeue_stale(self, older_than_s: float) -> int:
        """Requeue `running` rows whose `heartbeat_at` is older than
        `older_than_s` seconds - recovers runs orphaned by a worker that
        crashed or was killed without a chance to call `release`. The
        attempt that worker used stays counted (issue #179).

        A requeued `full` run whose work directory already has a
        `structure_graph.json` (the CLI got far enough to at least
        structure the outline, possibly generate several sections) has its
        `options.resume` flipped to `True` before being handed to the next
        worker, so the retry resumes from what's already on disk instead of
        regenerating - and paying for - every section again (issue #52).

        Each row is requeued by its own UPDATE that repeats the staleness
        test, so a run whose heartbeat lands between the SELECT and the
        UPDATE keeps its lease."""
        cutoff = stale_cutoff(older_than_s)
        is_stale = stale(RunRecord, RunStatus.running, cutoff)
        candidate_stmt = select(
            RunRecord.id, RunRecord.kind, RunRecord.work_dir, RunRecord.options
        ).where(*is_stale)
        if _dialect_name(self._session) == "postgresql":
            candidate_stmt = candidate_stmt.with_for_update(skip_locked=True)
        candidates = (await self._session.execute(candidate_stmt)).all()

        requeued = 0
        for row in candidates:
            values: dict[str, Any] = dict(
                status=RunStatus.queued,
                locked_by=None,
                started_at=None,
                heartbeat_at=None,
            )
            if row.kind == RunKind.full and not (row.options or {}).get("resume"):
                graph_path = Path(row.work_dir) / OUT_DIRNAME / _STRUCTURE_GRAPH_FILENAME
                if await run_in_threadpool(graph_path.is_file):
                    values["options"] = {**(row.options or {}), "resume": True}
            result = await self._session.execute(
                update(RunRecord).where(RunRecord.id == row.id, *is_stale).values(**values)
            )
            requeued += result.rowcount or 0

        await self._session.commit()
        return requeued
