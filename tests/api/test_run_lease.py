"""Issue #197: a claimed run keeps its lease, and notices a worker shutdown,
while it is being prepared - not only while the CLI runs.

Driven through the real worker entry point (`_claim_and_execute`), with the
lease renewed on its own connection the way the worker does it, and a source
download made slow by the object store.
"""

from __future__ import annotations

import asyncio
import io
import uuid
from collections.abc import AsyncIterator
from datetime import datetime, timezone
from pathlib import Path

import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from api.domain.models import File, FileKind, Run, RunStatus, Source, SourceStatus, SourceType
from api.infrastructure.db.file_repository import SqlAlchemyFileRepository
from api.infrastructure.db.repositories import SqlAlchemyProjectRepository
from api.infrastructure.db.run_repository import SqlAlchemyRunEventRepository, SqlAlchemyRunRepository
from api.infrastructure.db.source_repository import SqlAlchemySourceRepository
from api.infrastructure.queue.postgres import SqlAlchemyRunQueue
from api.infrastructure.storage.memory import InMemoryFileStorage
from api.worker.__main__ import _claim_and_execute
from tests.api.test_generation_service import _make_project, _make_run, _settings

_STALE_S = 1  # requeue a run whose lease was not renewed for a second


@pytest_asyncio.fixture
async def session_factory(isolated_session_factory):
    """Own connection per session: the lease is renewed beside the run's work."""
    yield isolated_session_factory


class _SlowStorage(InMemoryFileStorage):
    """Each download takes `delay_s` before its first byte (a large source on a slow store)."""

    def __init__(self, delay_s: float) -> None:
        super().__init__()
        self.delay_s = delay_s
        self.started = asyncio.Event()

    async def open(self, key: str) -> AsyncIterator[bytes]:
        inner = await super().open(key)

        async def slow() -> AsyncIterator[bytes]:
            self.started.set()
            await asyncio.sleep(self.delay_s)
            async for chunk in inner:
                yield chunk

        return slow()


async def _queued_run_with_a_source(
    session_factory: async_sessionmaker[AsyncSession], storage: InMemoryFileStorage, tmp_path: Path
) -> Run:
    content = b"# Notes\n\nSome reference material.\n"
    async with session_factory() as session:
        project = await SqlAlchemyProjectRepository(session).add(_make_project())
        file = File(
            id=uuid.uuid4(),
            storage_key="uploads/notes.md",
            filename="notes.md",
            content_type="text/markdown",
            size_bytes=len(content),
            sha256="0" * 64,
            kind=FileKind.upload,
            kb_eligible=True,
        )
        await SqlAlchemyFileRepository(session).add(file)
        await storage.put(file.storage_key, io.BytesIO(content), "text/markdown")
        await SqlAlchemySourceRepository(session).add(
            Source(
                id=uuid.uuid4(),
                project_id=project.id,
                file_id=file.id,
                source_type=SourceType.md,
                authors=None,
                year=None,
                doi=None,
                url=None,
                description=None,
                chunks_count=None,
                status=SourceStatus.ready,
                created_at=datetime.now(timezone.utc),
                deleted_at=None,
            )
        )
        return await SqlAlchemyRunRepository(session).add(
            _make_run(
                project.id,
                tmp_path / "run",
                status=RunStatus.queued,
                locked_by=None,
                heartbeat_at=None,
                started_at=None,
            )
        )


async def _get(session_factory: async_sessionmaker[AsyncSession], run_id: uuid.UUID) -> Run:
    async with session_factory() as session:
        run = await SqlAlchemyRunRepository(session).get(run_id)
    assert run is not None
    return run


async def test_a_preparation_slower_than_the_stale_window_keeps_its_run(
    session_factory: async_sessionmaker[AsyncSession], tmp_path: Path
) -> None:
    """A source download three times longer than `WORKER_STALE_S`, with the
    stale sweep running all along: the run is never requeued (which would
    have used up an attempt and started it a second time) and succeeds."""
    storage = _SlowStorage(delay_s=3 * _STALE_S)
    run = await _queued_run_with_a_source(session_factory, storage, tmp_path)
    requeued = 0

    async def sweep() -> None:
        nonlocal requeued
        while True:
            async with session_factory() as session:
                requeued += await SqlAlchemyRunQueue(session).requeue_stale(_STALE_S)
            await asyncio.sleep(0.1)

    sweeper = asyncio.create_task(sweep())
    try:
        claimed = await asyncio.wait_for(
            _claim_and_execute(session_factory, storage, _settings(worker_stale_s=_STALE_S), "worker-1"),
            timeout=30,
        )
    finally:
        sweeper.cancel()
        await asyncio.gather(sweeper, return_exceptions=True)

    assert claimed
    assert requeued == 0
    finished = await _get(session_factory, run.id)
    assert finished.status == RunStatus.succeeded
    assert finished.attempts == 1


async def test_a_shutdown_during_the_source_download_releases_the_run_at_once(
    session_factory: async_sessionmaker[AsyncSession], tmp_path: Path
) -> None:
    """SIGTERM while a source is still downloading: the run goes back to the
    queue within the container's grace period, its attempt refunded, instead
    of finishing the download, starting the CLI and being SIGKILLed - which
    left it `running` until the stale sweep requeued it with the attempt used."""
    storage = _SlowStorage(delay_s=60)
    run = await _queued_run_with_a_source(session_factory, storage, tmp_path)
    stop = asyncio.Event()

    worker = asyncio.create_task(
        _claim_and_execute(session_factory, storage, _settings(worker_stale_s=_STALE_S), "worker-1", stop)
    )
    await asyncio.wait_for(storage.started.wait(), timeout=10)
    stop.set()
    assert await asyncio.wait_for(worker, timeout=5)

    released = await _get(session_factory, run.id)
    assert released.status == RunStatus.queued
    assert released.locked_by is None
    assert released.attempts == 0
    async with session_factory() as session:
        events = await SqlAlchemyRunEventRepository(session).list_after(run.id, 0, 100)
    assert [e.stage for e in events] == ["worker"]
