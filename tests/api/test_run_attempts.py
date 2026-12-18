"""Issue #179: a run whose worker dies on every claim (e.g. OOM-killed during
the KB build) is requeued by `requeue_stale` at most `RUN_MAX_ATTEMPTS`
times; the claim after that fails it with a reason instead of looping."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from api.domain.models import Run, RunStatus, attempts_left
from api.infrastructure.db.models import RunRecord
from api.infrastructure.db.repositories import SqlAlchemyProjectRepository
from api.infrastructure.db.run_repository import SqlAlchemyRunEventRepository, SqlAlchemyRunRepository
from api.infrastructure.queue.postgres import SqlAlchemyRunQueue
from api.infrastructure.storage.memory import InMemoryFileStorage
from tests.api.test_generation_service import _make_project, _make_run, _make_service, _settings


async def _seed_queued(session: AsyncSession, work_dir: Path) -> Run:
    project = await SqlAlchemyProjectRepository(session).add(_make_project())
    return await SqlAlchemyRunRepository(session).add(
        _make_run(project.id, work_dir, status=RunStatus.queued, locked_by=None, heartbeat_at=None, started_at=None)
    )


async def _worker_dies(session: AsyncSession, run_id: uuid.UUID, worker_id: str) -> int:
    """Claim the run, then let its heartbeat go stale (the worker was killed
    without releasing) and run the housekeeping sweep."""
    claimed = await SqlAlchemyRunQueue(session).claim(worker_id)
    assert claimed is not None and claimed.id == run_id
    await session.execute(
        update(RunRecord)
        .where(RunRecord.id == run_id)
        .values(heartbeat_at=datetime.now(timezone.utc) - timedelta(seconds=600))
    )
    await session.commit()
    assert await SqlAlchemyRunQueue(session).requeue_stale(older_than_s=300) == 1
    return claimed.attempts


def test_attempts_left() -> None:
    assert attempts_left(0, 1) and attempts_left(2, 3)
    assert not attempts_left(3, 3) and not attempts_left(4, 3)


async def test_claim_counts_release_refunds_and_a_lost_worker_keeps_the_attempt(
    session_factory: async_sessionmaker[AsyncSession], tmp_path: Path
) -> None:
    async with session_factory() as session:
        run = await _seed_queued(session, tmp_path / "run")
        queue = SqlAlchemyRunQueue(session)
        repo = SqlAlchemyRunRepository(session)
        assert run.attempts == 0

        claimed = await queue.claim("worker-1")
        assert claimed is not None and claimed.attempts == 1
        assert await queue.release(run.id, "worker-1")  # graceful shutdown
        assert (await repo.get(run.id)).attempts == 0

        assert await _worker_dies(session, run.id, "worker-1") == 1
        after = await repo.get(run.id)
        assert after.status == RunStatus.queued and after.attempts == 1


async def test_requeue_stale_keeps_a_lease_renewed_after_the_select(
    session_factory: async_sessionmaker[AsyncSession], tmp_path: Path, monkeypatch
) -> None:
    """The guarded UPDATE repeats the staleness test: a heartbeat that lands
    between the sweep's SELECT and its UPDATE keeps the run with its worker."""
    import api.infrastructure.queue.postgres as postgres

    async with session_factory() as session:
        run = await _seed_queued(session, tmp_path / "run")
        queue = SqlAlchemyRunQueue(session)
        await queue.claim("worker-1")
        await session.execute(
            update(RunRecord)
            .where(RunRecord.id == run.id)
            .values(heartbeat_at=datetime.now(timezone.utc) - timedelta(seconds=600))
        )
        await session.commit()

        original = postgres.run_in_threadpool

        async def heartbeat_then_check(fn, *args, **kwargs):
            # The sweep checks the work dir between its SELECT and UPDATE.
            assert await queue.heartbeat(run.id, "worker-1")
            return await original(fn, *args, **kwargs)

        monkeypatch.setattr(postgres, "run_in_threadpool", heartbeat_then_check)
        assert await queue.requeue_stale(older_than_s=300) == 0
        after = await SqlAlchemyRunRepository(session).get(run.id)

    assert after.status == RunStatus.running and after.locked_by == "worker-1"


async def test_crash_loop_fails_the_run_after_run_max_attempts(
    session_factory: async_sessionmaker[AsyncSession], tmp_path: Path
) -> None:
    settings = _settings(run_max_attempts=3)
    async with session_factory() as session:
        run = await _seed_queued(session, tmp_path / "run")
        for attempt in range(1, 4):
            assert await _worker_dies(session, run.id, f"worker-{attempt}") == attempt

        claimed = await SqlAlchemyRunQueue(session).claim("worker-4")
        assert claimed is not None and claimed.attempts == 4
        service = _make_service(session, InMemoryFileStorage(), settings, worker_id="worker-4")
        finished = await service.execute(claimed)
        events, _ = await SqlAlchemyRunEventRepository(session).list(run.id, 0, 100)

    assert finished.status == RunStatus.failed
    assert finished.error == "the worker stopped 3 times while running this run (out of memory?)"
    assert finished.finished_at is not None and finished.locked_by == "worker-4"
    assert not (tmp_path / "run").exists()  # the CLI was never started again
    assert events[-1].stage == "done" and events[-1].payload["error"] == finished.error


async def test_a_run_under_the_cap_runs_normally_after_its_worker_died(
    session_factory: async_sessionmaker[AsyncSession], tmp_path: Path
) -> None:
    settings = _settings(run_max_attempts=3)
    async with session_factory() as session:
        run = await _seed_queued(session, tmp_path / "run")
        for attempt in range(1, 3):
            await _worker_dies(session, run.id, f"worker-{attempt}")

        claimed = await SqlAlchemyRunQueue(session).claim("worker-3")
        assert claimed is not None and claimed.attempts == 3
        service = _make_service(session, InMemoryFileStorage(), settings, worker_id="worker-3")
        finished = await service.execute(claimed)

    assert finished.status == RunStatus.succeeded
