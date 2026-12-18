"""Upload-time background work on sources (issue #175).

When a source is attached, `SourceService.add` queues one `source_jobs` row
for every registered handler whose `applies_to(source, file)` is true; the
worker's source-job loops (`api/worker/__main__.py`) claim them and run the
handler through `SourceJobRunner`, separately from generation runs, so a
multi-hour book run never delays a two-second lookup.

Adding a kind
-------------
Write a class satisfying `SourceJobHandler` (put the reusable logic in the
engine, keep the handler a thin adapter) and add an instance to
`SOURCE_JOB_HANDLERS` below. That tuple is the only place kinds are
registered: the API enqueues and accepts re-enqueue requests for exactly these
kinds, and a worker claims only the kinds it has handlers for (so during a
rolling deploy an older worker never claims a kind it cannot run).

Handler contract
----------------
* `run(ctx)` returns a JSON-serialisable dict (stored as the job's `result`)
  or None. Raising fails the attempt: it is retried with exponential backoff
  until `SOURCE_JOB_MAX_ATTEMPTS` claims were used, then the job is `failed`
  with the exception text as its `error`.
* A heartbeat runs in the background while the handler runs; a handler doing
  long work may also call `await ctx.heartbeat()`, which raises `LeaseLost`
  once the job is no longer this worker's (the source was deleted, or the
  sweep recovered the job). The runner then cancels the handler.
* The handler task is cancelled on lease loss, timeout
  (`SOURCE_JOB_TIMEOUT_S`) and worker shutdown, so long blocking work belongs
  in a thread that checks back, or a subprocess - not a blocking call on the
  event loop.
* Attempts can repeat (a worker may die after the handler's side effects), so
  a handler must be idempotent.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import tempfile
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any, Protocol

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from api.core.settings import Settings
from api.domain.models import File, Source, SourceJob
from api.domain.ports import FileStorage
from api.infrastructure.db.file_repository import SqlAlchemyFileRepository
from api.infrastructure.db.source_repository import SqlAlchemySourceRepository
from api.infrastructure.queue.source_jobs import SqlAlchemySourceJobQueue

logger = logging.getLogger(__name__)


class LeaseLost(Exception):
    """The job is no longer leased to this worker: it was cancelled (its
    source was deleted) or recovered by the stale sweep."""


@dataclass(frozen=True)
class SourceJobContext:
    """What a handler gets for one attempt."""

    job: SourceJob
    source: Source
    file: File
    settings: Settings
    _storage: FileStorage = field(repr=False)
    _renew_lease: Callable[[], Awaitable[bool]] = field(repr=False)

    @property
    def project_id(self) -> uuid.UUID:
        return self.job.project_id

    async def heartbeat(self) -> None:
        """Renew the job's lease; raises `LeaseLost` when it is gone."""
        if not await self._renew_lease():
            raise LeaseLost(f"source job {self.job.id} is no longer leased to this worker")

    @contextlib.asynccontextmanager
    async def download(self) -> AsyncIterator[Path]:
        """The source's file, copied from object storage to a temporary path
        (keeping its file name and extension) that is removed on exit."""
        with tempfile.TemporaryDirectory(prefix="source-job-") as directory:
            path = Path(directory) / (Path(self.file.filename).name or "source")
            with path.open("wb") as handle:
                async for chunk in await self._storage.open(self.file.storage_key):
                    await asyncio.to_thread(handle.write, chunk)
            yield path


class SourceJobHandler(Protocol):
    kind: str

    def applies_to(self, source: Source, file: File) -> bool: ...

    async def run(self, ctx: SourceJobContext) -> Mapping[str, Any] | None: ...


class SourceJobRegistry:
    """`kind -> handler`; see the module docstring."""

    def __init__(self, handlers: Iterable[SourceJobHandler] = ()) -> None:
        self._handlers: dict[str, SourceJobHandler] = {}
        for handler in handlers:
            self.register(handler)

    def register(self, handler: SourceJobHandler) -> None:
        if handler.kind in self._handlers:
            raise ValueError(f"source job kind {handler.kind!r} is registered twice")
        self._handlers[handler.kind] = handler

    def get(self, kind: str) -> SourceJobHandler | None:
        return self._handlers.get(kind)

    @property
    def kinds(self) -> tuple[str, ...]:
        return tuple(self._handlers)

    def applicable(self, source: Source, file: File) -> list[SourceJobHandler]:
        return [handler for handler in self._handlers.values() if handler.applies_to(source, file)]


# Every upload-time job kind, in enqueue order. Empty until the first kind
# (`bibliography`, issue #175) lands.
SOURCE_JOB_HANDLERS: tuple[SourceJobHandler, ...] = ()


@lru_cache
def default_registry() -> SourceJobRegistry:
    return SourceJobRegistry(SOURCE_JOB_HANDLERS)


class SourceJobRunner:
    """Claims and runs source jobs for one worker loop (`worker_id`)."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        storage: FileStorage,
        settings: Settings,
        registry: SourceJobRegistry,
        worker_id: str,
    ) -> None:
        self._session_factory = session_factory
        self._storage = storage
        self._settings = settings
        self._registry = registry
        self._worker_id = worker_id

    @property
    def _heartbeat_interval_s(self) -> float:
        return self._settings.source_job_stale_s / 4

    async def run_next(self, stop_event: asyncio.Event) -> bool:
        """Claim one due job and run it to an outcome; False if none was due."""
        kinds = self._registry.kinds
        if not kinds:
            return False
        async with self._session_factory() as session:
            job = await SqlAlchemySourceJobQueue(session).claim(self._worker_id, kinds)
        if job is None:
            return False
        logger.info(
            "claimed source job %s (%s, source %s, attempt %s/%s)",
            job.id, job.kind, job.source_id, job.attempts, job.max_attempts,
        )
        await self._execute(job, stop_event)
        return True

    async def _execute(self, job: SourceJob, stop_event: asyncio.Event) -> None:
        handler = self._registry.get(job.kind)
        loaded = await self._load(job)
        if handler is None or loaded is None:
            # The claim filters both out, so only a race gets here: a source
            # deleted in between (its job is cancelled, and `fail` is a no-op).
            await self._fail(job, "the source is no longer available")
            return
        source, file = loaded
        ctx = SourceJobContext(
            job=job,
            source=source,
            file=file,
            settings=self._settings,
            _storage=self._storage,
            _renew_lease=lambda: self._renew_lease(job),
        )
        lease_lost = asyncio.Event()
        work = asyncio.create_task(handler.run(ctx), name=f"source-job-{job.id}")
        watchers = [
            asyncio.create_task(self._heartbeat_loop(job, lease_lost)),
            asyncio.create_task(stop_event.wait()),
            asyncio.create_task(lease_lost.wait()),
        ]
        try:
            await asyncio.wait(
                {work, *watchers},
                timeout=self._settings.source_job_timeout_s,
                return_when=asyncio.FIRST_COMPLETED,
            )
        finally:
            for watcher in watchers:
                watcher.cancel()
            await asyncio.gather(*watchers, return_exceptions=True)

        if not work.done():
            work.cancel()
            await asyncio.gather(work, return_exceptions=True)
            if lease_lost.is_set():
                logger.info("source job %s: lease lost, handler abandoned", job.id)
            elif stop_event.is_set():
                released = await self._release(job)
                logger.info("source job %s: worker stopping, handed back=%s", job.id, released)
            else:
                timeout = self._settings.source_job_timeout_s
                await self._fail(job, f"timed out after {timeout:g} s")
            return

        error = work.exception()
        if error is None:
            await self._complete(job, work.result())
        elif isinstance(error, LeaseLost):
            logger.info("source job %s: lease lost, handler stopped", job.id)
        else:
            logger.warning("source job %s (%s) failed: %r", job.id, job.kind, error)
            await self._fail(job, f"{type(error).__name__}: {error}")

    async def _load(self, job: SourceJob) -> tuple[Source, File] | None:
        async with self._session_factory() as session:
            source = await SqlAlchemySourceRepository(session).get(job.project_id, job.source_id)
            if source is None or source.file_id is None:
                return None
            file = await SqlAlchemyFileRepository(session).get(source.file_id)
        return (source, file) if file is not None else None

    async def _heartbeat_loop(self, job: SourceJob, lease_lost: asyncio.Event) -> None:
        while True:
            await asyncio.sleep(self._heartbeat_interval_s)
            try:
                renewed = await self._renew_lease(job)
            except Exception:  # noqa: BLE001 - a DB hiccup; the next beat retries
                logger.exception("source job %s: heartbeat failed", job.id)
                continue
            if not renewed:
                lease_lost.set()
                return

    async def _renew_lease(self, job: SourceJob) -> bool:
        async with self._session_factory() as session:
            return await SqlAlchemySourceJobQueue(session).heartbeat(job.id, self._worker_id)

    async def _complete(self, job: SourceJob, result: Mapping[str, Any] | None) -> None:
        try:
            async with self._session_factory() as session:
                stored = await SqlAlchemySourceJobQueue(session).complete(
                    job.id, self._worker_id, result
                )
        except Exception as exc:  # noqa: BLE001 - e.g. a result that is not JSON
            logger.exception("source job %s: storing the result failed", job.id)
            await self._fail(job, f"the result could not be stored: {type(exc).__name__}: {exc}")
            return
        logger.info("source job %s (%s) succeeded (stored=%s)", job.id, job.kind, stored)

    async def _fail(self, job: SourceJob, error: str) -> None:
        async with self._session_factory() as session:
            status = await SqlAlchemySourceJobQueue(session).fail(
                job.id,
                self._worker_id,
                error,
                backoff_base_s=self._settings.source_job_backoff_base_s,
            )
        logger.info("source job %s: attempt failed, now %s", job.id, status)

    async def _release(self, job: SourceJob) -> bool:
        async with self._session_factory() as session:
            return await SqlAlchemySourceJobQueue(session).release(job.id, self._worker_id)
