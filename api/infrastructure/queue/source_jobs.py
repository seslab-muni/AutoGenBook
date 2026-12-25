"""Postgres-backed queue of upload-time source jobs (`source_jobs`, issue #175).

Same claiming scheme as the run queue (`postgres.py`): `claim` picks the oldest
`queued` row whose `available_at` has passed with `SELECT ... FOR UPDATE SKIP
LOCKED` (Postgres only; the sqlite test suite has no row locks, and the
`status = 'queued'` re-check on the UPDATE keeps a claim correct there, just
not under real concurrency). Lease and attempt rules are the ones the run
queue uses too (`api.infrastructure.queue.lease`): every claim counts an
attempt, a graceful release refunds it, and both a failed attempt and a lost
worker (stale heartbeat) are retried only while `attempts_left` allows it.

Every transition after the claim is a compare-and-set on `status = 'running'
AND locked_by = <worker>`, so a worker whose lease was taken away (stale
sweep, source deleted) cannot overwrite the row: its call returns False/None.

All lease and schedule timestamps come from the database clock, so clock skew
between worker pods can never make a live lease look stale.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

import sqlalchemy as sa
from sqlalchemy import delete, exists, func, or_, select, update
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from api.domain.models import (
    SOURCE_JOB_ACTIVE_STATUSES,
    SourceJob,
    SourceJobStatus,
    attempts_left,
)
from api.infrastructure.db.models import SOURCE_JOB_ACTIVE_SQL, ProjectRecord, SourceJobRecord, SourceRecord
from api.infrastructure.queue.lease import held, refunded_attempts, stale

# Longest wait between two attempts, whatever the base and attempt number.
MAX_BACKOFF_S = 3600.0
# Stored `error` text is cut to this many characters.
MAX_ERROR_CHARS = 2000

_ACTIVE = tuple(status.value for status in SOURCE_JOB_ACTIVE_STATUSES)
_ACTIVE_PREDICATE = SourceJobRecord.status.in_(_ACTIVE)
_FINISHED = tuple(
    status.value for status in SourceJobStatus if status not in SOURCE_JOB_ACTIVE_STATUSES
)
_TABLE = SourceJobRecord.__table__


def backoff_delay_s(attempts: int, base_s: float) -> float:
    """Delay before retrying a job that has used `attempts` attempts."""
    return min(base_s * 2 ** max(attempts - 1, 0), MAX_BACKOFF_S)


def _aware(value: datetime | None) -> datetime | None:
    # SQLite drops tzinfo on round-trip; everything is written in UTC.
    if value is None or value.tzinfo is not None:
        return value
    return value.replace(tzinfo=timezone.utc)


def _to_domain(row: Any) -> SourceJob:
    return SourceJob(
        id=row.id,
        project_id=row.project_id,
        source_id=row.source_id,
        kind=row.kind,
        status=SourceJobStatus(row.status),
        payload=dict(row.payload or {}),
        result=row.result,
        error=row.error,
        attempts=row.attempts,
        max_attempts=row.max_attempts,
        locked_by=row.locked_by,
        heartbeat_at=_aware(row.heartbeat_at),
        available_at=_aware(row.available_at),
        created_at=_aware(row.created_at),
        started_at=_aware(row.started_at),
        finished_at=_aware(row.finished_at),
        updated_at=_aware(row.updated_at),
        requested_by=row.requested_by,
    )


def _truncate(error: str) -> str:
    return error if len(error) <= MAX_ERROR_CHARS else error[: MAX_ERROR_CHARS - 1] + "…"


def _live_source_ids():
    """Sources that are neither soft-deleted nor in a soft-deleted project."""
    return (
        select(SourceRecord.id)
        .join(ProjectRecord, ProjectRecord.id == SourceRecord.project_id)
        .where(SourceRecord.deleted_at.is_(None), ProjectRecord.deleted_at.is_(None))
    )


@dataclass(frozen=True)
class StaleRecovery:
    requeued: int = 0
    failed: int = 0


class SqlAlchemySourceJobQueue:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    @property
    def _is_postgres(self) -> bool:
        dialect = getattr(self._session.bind, "dialect", None)
        return dialect is None or dialect.name == "postgresql"

    def _db_now(self, offset_s: float = 0.0) -> sa.ColumnElement[datetime]:
        """The database's current time, shifted by `offset_s` seconds."""
        if self._is_postgres:
            if not offset_s:
                return func.now()
            return func.now() + sa.cast(f"{offset_s:f} seconds", postgresql.INTERVAL)
        # SQLite: the same text format SQLAlchemy stores datetimes in, so
        # comparisons with stored values stay lexicographically correct.
        return func.strftime("%Y-%m-%d %H:%M:%f", "now", f"{offset_s:+f} seconds")

    async def commit(self) -> None:
        await self._session.commit()

    # ------------------------------------------------------------------
    # API side
    # ------------------------------------------------------------------

    async def enqueue(
        self,
        *,
        project_id: uuid.UUID,
        source_id: uuid.UUID,
        kind: str,
        max_attempts: int,
        payload: Mapping[str, Any] | None = None,
        commit: bool = True,
        requested_by: uuid.UUID | None = None,
    ) -> tuple[SourceJob, bool]:
        """Queue a `kind` job for the source, or return the one already queued
        or running (one active job per source and kind). The flag is True when
        a new job was queued; an active job keeps its own `requested_by`."""
        insert = postgresql.insert if self._is_postgres else sqlite.insert
        for _ in range(3):
            now = self._db_now()
            outcome = await self._session.execute(
                insert(SourceJobRecord)
                .values(
                    id=uuid.uuid4(),
                    project_id=project_id,
                    source_id=source_id,
                    kind=kind,
                    status=SourceJobStatus.queued.value,
                    payload=dict(payload or {}),
                    attempts=0,
                    max_attempts=max_attempts,
                    available_at=now,
                    created_at=now,
                    updated_at=now,
                    requested_by=requested_by,
                )
                .on_conflict_do_nothing(
                    index_elements=["source_id", "kind"],
                    # The index's own predicate as literal SQL, never bind parameters: Postgres
                    # infers the arbiter index while planning, and a generic plan (psycopg
                    # prepares a statement from its 5th run on a connection) cannot prove
                    # `status IN ($1, $2)` implies the index predicate - every enqueue on that
                    # connection then fails with "no unique or exclusion constraint matching".
                    index_where=sa.text(SOURCE_JOB_ACTIVE_SQL),
                )
                .returning(SourceJobRecord.id)
            )
            inserted = outcome.scalar_one_or_none() is not None
            row = (
                await self._session.execute(
                    select(_TABLE).where(
                        SourceJobRecord.source_id == source_id,
                        SourceJobRecord.kind == kind,
                        _ACTIVE_PREDICATE,
                    )
                )
            ).one_or_none()
            # None only if the conflicting active job finished between the two
            # statements; the next insert then goes through.
            if row is not None:
                if commit:
                    await self._session.commit()
                return _to_domain(row), inserted
        raise RuntimeError(f"could not enqueue a {kind!r} job for source {source_id}")

    async def cancel_for_source(self, source_id: uuid.UUID) -> int:
        """Cancel the source's queued and running jobs. A running job's worker
        loses its lease at its next heartbeat and abandons the handler."""
        now = self._db_now()
        result = await self._session.execute(
            update(SourceJobRecord)
            .where(SourceJobRecord.source_id == source_id, _ACTIVE_PREDICATE)
            .values(status=SourceJobStatus.cancelled.value, finished_at=now, updated_at=now)
        )
        await self._session.commit()
        return result.rowcount or 0

    async def latest_for_sources(
        self, source_ids: Sequence[uuid.UUID]
    ) -> dict[uuid.UUID, list[SourceJob]]:
        """The newest job of every kind for each source, in one query."""
        if not source_ids:
            return {}
        rank = (
            func.row_number()
            .over(
                partition_by=(SourceJobRecord.source_id, SourceJobRecord.kind),
                order_by=(SourceJobRecord.created_at.desc(), SourceJobRecord.id.desc()),
            )
            .label("rank")
        )
        ranked = (
            select(_TABLE, rank).where(SourceJobRecord.source_id.in_(list(source_ids))).subquery()
        )
        rows = (
            await self._session.execute(
                select(ranked).where(ranked.c.rank == 1).order_by(ranked.c.kind)
            )
        ).all()
        jobs: dict[uuid.UUID, list[SourceJob]] = {}
        for row in rows:
            jobs.setdefault(row.source_id, []).append(_to_domain(row))
        return jobs

    # ------------------------------------------------------------------
    # Worker side
    # ------------------------------------------------------------------

    async def claim(self, worker_id: str, kinds: Sequence[str]) -> SourceJob | None:
        """Lease the oldest due `queued` job of one of `kinds` (the kinds this
        worker has handlers for) on a live source, counting an attempt."""
        if not kinds:
            return None
        candidate = (
            select(SourceJobRecord.id)
            .where(
                SourceJobRecord.status == SourceJobStatus.queued.value,
                SourceJobRecord.available_at <= self._db_now(),
                SourceJobRecord.kind.in_(list(kinds)),
                SourceJobRecord.source_id.in_(_live_source_ids()),
            )
            .order_by(SourceJobRecord.available_at, SourceJobRecord.created_at)
            .limit(1)
        )
        if self._is_postgres:
            candidate = candidate.with_for_update(skip_locked=True, of=SourceJobRecord)
        job_id = await self._session.scalar(candidate)
        if job_id is None:
            await self._session.commit()
            return None
        now = self._db_now()
        row = (
            await self._session.execute(
                update(SourceJobRecord)
                .where(
                    SourceJobRecord.id == job_id,
                    SourceJobRecord.status == SourceJobStatus.queued.value,
                )
                .values(
                    status=SourceJobStatus.running.value,
                    attempts=SourceJobRecord.attempts + 1,
                    locked_by=worker_id,
                    heartbeat_at=now,
                    started_at=now,
                    updated_at=now,
                )
                .returning(_TABLE)
            )
        ).one_or_none()
        await self._session.commit()
        # None: lost the race between the SELECT and the UPDATE (sqlite only).
        return _to_domain(row) if row is not None else None

    def _leased(self, job_id: uuid.UUID, worker_id: str):
        return held(SourceJobRecord, job_id, worker_id, SourceJobStatus.running.value)

    async def heartbeat(self, job_id: uuid.UUID, worker_id: str) -> bool:
        """Renew the lease; False when it is no longer this worker's."""
        now = self._db_now()
        result = await self._session.execute(
            update(SourceJobRecord)
            .where(*self._leased(job_id, worker_id))
            .values(heartbeat_at=now, updated_at=now)
        )
        await self._session.commit()
        return (result.rowcount or 0) > 0

    async def complete(
        self, job_id: uuid.UUID, worker_id: str, result: Mapping[str, Any] | None
    ) -> bool:
        now = self._db_now()
        outcome = await self._session.execute(
            update(SourceJobRecord)
            .where(*self._leased(job_id, worker_id))
            .values(
                status=SourceJobStatus.succeeded.value,
                result=dict(result) if result is not None else None,
                error=None,
                finished_at=now,
                updated_at=now,
            )
        )
        await self._session.commit()
        return (outcome.rowcount or 0) > 0

    async def fail(
        self,
        job_id: uuid.UUID,
        worker_id: str,
        error: str,
        *,
        backoff_base_s: float,
        permanent: bool = False,
    ) -> SourceJobStatus | None:
        """Record a failed attempt: back to `queued` after a backoff while
        attempts remain (and the failure is not `permanent`), else `failed`.
        Returns the new status, or None when the lease was already lost."""
        row = (
            await self._session.execute(
                select(SourceJobRecord.attempts, SourceJobRecord.max_attempts).where(
                    *self._leased(job_id, worker_id)
                )
            )
        ).one_or_none()
        if row is None:
            await self._session.commit()
            return None
        status = (
            SourceJobStatus.failed
            if permanent
            else self._after_lost_attempt(row.attempts, row.max_attempts)
        )
        values = self._transition_values(status, row.attempts, _truncate(error), backoff_base_s)
        outcome = await self._session.execute(
            update(SourceJobRecord).where(*self._leased(job_id, worker_id)).values(**values)
        )
        await self._session.commit()
        return status if (outcome.rowcount or 0) > 0 else None

    async def release(self, job_id: uuid.UUID, worker_id: str) -> bool:
        """Hand an interrupted job back (worker shutting down) without using up
        the attempt its claim counted; it is due again immediately."""
        now = self._db_now()
        outcome = await self._session.execute(
            update(SourceJobRecord)
            .where(*self._leased(job_id, worker_id))
            .values(
                status=SourceJobStatus.queued.value,
                attempts=refunded_attempts(SourceJobRecord),
                locked_by=None,
                heartbeat_at=None,
                started_at=None,
                available_at=now,
                updated_at=now,
            )
        )
        await self._session.commit()
        return (outcome.rowcount or 0) > 0

    # ------------------------------------------------------------------
    # Housekeeping (one replica at a time, under the sweep's advisory lock)
    # ------------------------------------------------------------------

    async def recover_stale(self, older_than_s: float, *, backoff_base_s: float) -> StaleRecovery:
        """Cancel active jobs of deleted sources/projects, then requeue
        `running` jobs whose heartbeat is older than `older_than_s` (a lost
        worker counts as a used attempt) or fail them at the cap."""
        now = self._db_now()
        await self._session.execute(
            update(SourceJobRecord)
            .where(_ACTIVE_PREDICATE, SourceJobRecord.source_id.not_in(_live_source_ids()))
            .values(status=SourceJobStatus.cancelled.value, finished_at=now, updated_at=now)
        )
        is_stale = stale(
            SourceJobRecord, SourceJobStatus.running.value, self._db_now(-older_than_s)
        )
        candidates = select(
            SourceJobRecord.id, SourceJobRecord.attempts, SourceJobRecord.max_attempts
        ).where(*is_stale)
        if self._is_postgres:
            candidates = candidates.with_for_update(skip_locked=True)
        requeued = failed = 0
        for row in (await self._session.execute(candidates)).all():
            status = self._after_lost_attempt(row.attempts, row.max_attempts)
            error = (
                "the worker running this job was lost "
                f"({row.attempts} of {row.max_attempts} attempts)"
            )
            values = self._transition_values(status, row.attempts, error, backoff_base_s)
            outcome = await self._session.execute(
                update(SourceJobRecord)
                .where(SourceJobRecord.id == row.id, *is_stale)
                .values(**values)
            )
            if not outcome.rowcount:
                continue
            if status is SourceJobStatus.queued:
                requeued += 1
            else:
                failed += 1
        await self._session.commit()
        return StaleRecovery(requeued=requeued, failed=failed)

    async def cancel_unknown_kinds(self, known_kinds: Sequence[str], older_than_s: float) -> int:
        """Cancel jobs queued longer than `older_than_s` whose kind has no
        handler (a kind that was removed or renamed) - nothing would ever
        claim them."""
        now = self._db_now()
        result = await self._session.execute(
            update(SourceJobRecord)
            .where(
                SourceJobRecord.status == SourceJobStatus.queued.value,
                SourceJobRecord.kind.not_in(list(known_kinds)),
                SourceJobRecord.created_at < self._db_now(-older_than_s),
            )
            .values(
                status=SourceJobStatus.cancelled.value,
                error="no handler is registered for this kind",
                finished_at=now,
                updated_at=now,
            )
        )
        await self._session.commit()
        return result.rowcount or 0

    async def prune_finished(self, older_than_s: float) -> int:
        """Delete finished jobs older than `older_than_s` that nobody shows any
        more: superseded by a newer job of the same source and kind, or of a
        deleted source/project. The latest job per kind of a live source is
        kept, whatever its age."""
        newer = aliased(SourceJobRecord)
        superseded = exists().where(
            newer.source_id == SourceJobRecord.source_id,
            newer.kind == SourceJobRecord.kind,
            newer.created_at > SourceJobRecord.created_at,
        )
        result = await self._session.execute(
            delete(SourceJobRecord).where(
                SourceJobRecord.status.in_(_FINISHED),
                SourceJobRecord.finished_at < self._db_now(-older_than_s),
                or_(superseded, SourceJobRecord.source_id.not_in(_live_source_ids())),
            )
        )
        await self._session.commit()
        return result.rowcount or 0

    @staticmethod
    def _after_lost_attempt(attempts: int, max_attempts: int) -> SourceJobStatus:
        if attempts_left(attempts, max_attempts):
            return SourceJobStatus.queued
        return SourceJobStatus.failed

    def _transition_values(
        self, status: SourceJobStatus, attempts: int, error: str, backoff_base_s: float
    ) -> dict[str, Any]:
        now = self._db_now()
        values: dict[str, Any] = dict(status=status.value, error=error, updated_at=now)
        if status is SourceJobStatus.queued:
            values.update(
                locked_by=None,
                heartbeat_at=None,
                started_at=None,
                available_at=self._db_now(backoff_delay_s(attempts, backoff_base_s)),
            )
        else:
            values.update(finished_at=now)
        return values
