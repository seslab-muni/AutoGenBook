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
`SOURCE_JOB_HANDLERS` in `api/application/source_job_kinds.py` (a module of
its own because handlers import this one). That tuple is the only place kinds
are registered: the API queues on upload, and accepts re-enqueue requests for, the kinds
whose `applies_to` is true for the file (a kind that never applies is queued only
by a migration), and a worker claims only the kinds it has handlers for (so during a
rolling deploy an older worker never claims a kind it cannot run).

Handler contract
----------------
* `run(ctx)` returns a JSON-serialisable mapping (stored as the job's
  `result`) or None.
* Raising fails the attempt; it is retried with exponential backoff until
  `SOURCE_JOB_MAX_ATTEMPTS` claims were used, then the job is `failed`. The
  job's `error` is shown to users, so it is never the raw exception text
  (which can carry URLs, query strings, paths): raise `SourceJobError(message)`
  with a message fit for users, or `PermanentSourceJobError(message)` to fail
  at once without retries (e.g. an unreadable file). Any other exception is
  logged in full and stored as a generic message.
* Handlers share the worker's event loop with the run slots' heartbeats, so a
  handler must never block it: run CPU-bound or blocking I/O work through
  `await ctx.run_sync(fn, *args)` (a worker thread). The runner logs a warning
  when the loop was blocked.
* A heartbeat runs in the background while the handler runs; a handler doing
  long work may also call `await ctx.heartbeat()`, which raises `LeaseLost`
  once the job is no longer this worker's (the source was deleted, or the
  sweep recovered the job).
* The handler task is cancelled on lease loss, timeout (`SOURCE_JOB_TIMEOUT_S`)
  and worker shutdown. Cancelling does not stop a thread started by
  `run_sync`, so split long thread work into steps.
* Attempts can repeat (a worker may die after the handler's side effects), so
  a handler must be idempotent.
* `ctx.session()` opens a database session and `ctx.storage` is the object
  store, for handlers that keep results of their own (e.g. mined figures).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import tempfile
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol, TypeVar

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from api.application.access import ROLE_CAPABILITIES, Capability
from api.core.settings import Settings
from api.domain.models import File, Source, SourceJob, User
from api.domain.ports import FileStorage
from api.infrastructure.db.access_repository import SqlAlchemyAccessRepository
from api.infrastructure.db.file_repository import SqlAlchemyFileRepository
from api.infrastructure.db.repositories import SqlAlchemyProjectRepository
from api.infrastructure.db.user_repository import SqlAlchemyUserRepository
from api.infrastructure.db.source_repository import SqlAlchemySourceRepository
from api.infrastructure.queue.source_jobs import SqlAlchemySourceJobQueue

logger = logging.getLogger(__name__)

T = TypeVar("T")

# Stored (and shown to users) for failures whose own text is not.
UNEXPECTED_ERROR = "the job failed unexpectedly"
INTERRUPTED_ERROR = "the job was interrupted"
UNSTORABLE_RESULT_ERROR = "the job produced a result that could not be stored"
# A job's `reason` (issue #481) when it skipped its model step because the person it is for
# (`SourceJobContext.payer`) has no usable LLM key under `LLM_KEY_POLICY`: the source shows why
# its record or its figures' descriptions are missing.
NO_LLM_KEY_REASON = "no_llm_key"
# The heartbeat loop warns when its sleep overran by more than this.
_LOOP_LAG_WARNING_S = 1.0


class LeaseLost(Exception):
    """The job is no longer leased to this worker: it was cancelled (its
    source was deleted) or recovered by the stale sweep."""


class SourceJobError(Exception):
    """Fails the attempt with `message` as the job's user-facing `error`; the
    job is retried while attempts remain."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class PermanentSourceJobError(SourceJobError):
    """Fails the job at once, without retries (retrying cannot help)."""


@dataclass(frozen=True)
class SourceJobContext:
    """What a handler gets for one attempt."""

    job: SourceJob
    source: Source
    file: File
    settings: Settings
    _storage: FileStorage = field(repr=False)
    _renew_lease: Callable[[], Awaitable[bool]] = field(repr=False)
    _session_factory: async_sessionmaker[AsyncSession] = field(repr=False)

    @property
    def project_id(self) -> uuid.UUID:
        return self.job.project_id

    @property
    def storage(self) -> FileStorage:
        """The object store, for handlers that store files of their own."""
        return self._storage

    def session(self) -> AsyncSession:
        """A new database session for the handler's own reads and writes:
        `async with ctx.session() as session: ...`."""
        return self._session_factory()

    async def payer(self) -> User | None:
        """Whose LLM key a model call of this job uses ("pays whoever starts
        something", issue #341): the person who queued it (an upload, a
        re-queue) while they may still change the project's sources and their
        account is active; otherwise - a job queued by a migration, or a
        requester who has left - the project's owner. None when neither
        exists or is active (the deployment key, under `LLM_KEY_POLICY`).
        Under `PROJECT_ACCESS=observe` the requester pays whatever their role:
        they could attach the source, so they started the work."""
        async with self.session() as session:
            users = SqlAlchemyUserRepository(session)
            requester = self.job.requested_by
            if requester is not None:
                role = await SqlAlchemyAccessRepository(session).role(requester, self.project_id)
                if self.settings.project_access == "observe" or (
                    role is not None and Capability.sources in ROLE_CAPABILITIES[role]
                ):
                    user = await users.get_by_id(requester)
                    if user is not None and user.is_active:
                        return user
            project = await SqlAlchemyProjectRepository(session).get(self.project_id)
            if project is None:
                return None
            owner = await users.get_by_id(project.owner_id)
        return owner if owner is not None and owner.is_active else None

    async def heartbeat(self) -> None:
        """Renew the job's lease; raises `LeaseLost` when it is gone."""
        if not await self._renew_lease():
            raise LeaseLost(f"source job {self.job.id} is no longer leased to this worker")

    async def run_sync(self, fn: Callable[..., T], /, *args: Any, **kwargs: Any) -> T:
        """Run blocking `fn(*args, **kwargs)` in a worker thread, keeping the
        event loop (and the run slots' heartbeats) responsive."""
        return await asyncio.to_thread(fn, *args, **kwargs)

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
            _session_factory=self._session_factory,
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
        except asyncio.CancelledError:
            work.cancel()
            await asyncio.gather(work, return_exceptions=True)
            raise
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

        if work.cancelled():
            # The handler ended cancelled on its own (a cancel scope of its
            # own leaked); `work.exception()` would raise CancelledError here.
            logger.warning("source job %s (%s): the handler was cancelled", job.id, job.kind)
            await self._fail(job, INTERRUPTED_ERROR)
            return
        error = work.exception()
        if error is None:
            await self._complete(job, work.result())
        elif isinstance(error, LeaseLost):
            logger.info("source job %s: lease lost, handler stopped", job.id)
        elif isinstance(error, SourceJobError):
            permanent = isinstance(error, PermanentSourceJobError)
            logger.warning(
                "source job %s (%s) failed%s: %s",
                job.id, job.kind, " permanently" if permanent else "", error.message,
            )
            await self._fail(job, error.message, permanent=permanent)
        else:
            logger.error(
                "source job %s (%s) raised", job.id, job.kind,
                exc_info=(type(error), error, error.__traceback__),
            )
            await self._fail(job, UNEXPECTED_ERROR)

    async def _load(self, job: SourceJob) -> tuple[Source, File] | None:
        async with self._session_factory() as session:
            source = await SqlAlchemySourceRepository(session).get(job.project_id, job.source_id)
            if source is None or source.file_id is None:
                return None
            file = await SqlAlchemyFileRepository(session).get(source.file_id)
        return (source, file) if file is not None else None

    async def _heartbeat_loop(self, job: SourceJob, lease_lost: asyncio.Event) -> None:
        loop = asyncio.get_running_loop()
        while True:
            slept_from = loop.time()
            await asyncio.sleep(self._heartbeat_interval_s)
            lag = loop.time() - slept_from - self._heartbeat_interval_s
            if lag > _LOOP_LAG_WARNING_S:
                logger.warning(
                    "source job %s (%s): the event loop was blocked for %.1f s "
                    "(handlers must run blocking work through ctx.run_sync)",
                    job.id, job.kind, lag,
                )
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

    async def _complete(self, job: SourceJob, result: Any) -> None:
        # Only an unstorable result fails the attempt here; a database error
        # propagates, and the stale sweep recovers the job.
        if result is not None and not isinstance(result, Mapping):
            logger.error("source job %s: result is a %s, not a mapping", job.id, type(result))
            await self._fail(job, UNSTORABLE_RESULT_ERROR)
            return
        try:
            json.dumps(result, allow_nan=False)
        except (TypeError, ValueError):
            logger.exception("source job %s: the result is not JSON", job.id)
            await self._fail(job, UNSTORABLE_RESULT_ERROR)
            return
        async with self._session_factory() as session:
            stored = await SqlAlchemySourceJobQueue(session).complete(
                job.id, self._worker_id, result
            )
        logger.info("source job %s (%s) succeeded (stored=%s)", job.id, job.kind, stored)

    async def _fail(self, job: SourceJob, error: str, *, permanent: bool = False) -> None:
        async with self._session_factory() as session:
            status = await SqlAlchemySourceJobQueue(session).fail(
                job.id,
                self._worker_id,
                error,
                backoff_base_s=self._settings.source_job_backoff_base_s,
                permanent=permanent,
            )
        logger.info("source job %s: attempt failed, now %s", job.id, status)

    async def _release(self, job: SourceJob) -> bool:
        async with self._session_factory() as session:
            return await SqlAlchemySourceJobQueue(session).release(job.id, self._worker_id)
