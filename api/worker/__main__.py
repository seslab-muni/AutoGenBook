from __future__ import annotations

import asyncio
import logging
import os
import signal
import socket
import uuid

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from api.application.book_search import BookIndexer
from api.application.notifications import Notifier, prune_notifications
from api.application.runs import GenerationService, sweep_orphaned_work_dirs, sweep_stale_work_dirs
from api.application.source_job_kinds import default_registry
from api.application.source_jobs import SourceJobRegistry, SourceJobRunner
from api.core.db import get_engine, get_sessionmaker
from api.core.settings import get_settings
from api.infrastructure.db.digest_repository import SqlAlchemyDigestRepository
from api.infrastructure.db.comment_repository import SqlAlchemyCommentRepository
from api.infrastructure.db.access_repository import SqlAlchemyAccessRepository
from api.infrastructure.db.figure_repository import SqlAlchemySourceFigureRepository
from api.infrastructure.db.file_repository import SqlAlchemyFileRepository
from api.infrastructure.db.notification_repository import SqlAlchemyNotificationRepository
from api.infrastructure.db.outline_repository import SqlAlchemyOutlineRepository
from api.infrastructure.db.provenance_repository import SqlAlchemyProvenanceRepository
from api.infrastructure.db.repositories import SqlAlchemyProjectRepository
from api.infrastructure.db.run_artifact_repository import SqlAlchemyRunArtifactRepository
from api.infrastructure.db.run_repository import (
    SqlAlchemyRunEventRepository,
    SqlAlchemyRunRepository,
)
from api.infrastructure.db.source_repository import SqlAlchemySourceRepository
from api.infrastructure.db.user_repository import SqlAlchemyUserRepository
from api.infrastructure.queue.postgres import SqlAlchemyRunQueue
from api.infrastructure.queue.source_jobs import SqlAlchemySourceJobQueue
from api.infrastructure.storage.s3 import S3FileStorage
from engine.process import hide_environment

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger("api.worker")

WORKER_ID = f"{socket.gethostname()}:{os.getpid()}"

# Issue #134 phase 3: arbitrary constant `pg_try_advisory_lock`/`pg_advisory_
# unlock` key for the housekeeping sweep below - shared by every worker
# replica so at most one of them runs it per poll cycle. Chosen outside
# `hashtext()`'s int4 range so it can never collide with `SqlAlchemyRun
# Repository.lock_project_for_admission`'s own `hashtext(project_id)` keys
# (issue #134 review) - a collision there would block an admission request
# on this sweep's lock, not just cost it a poll cycle.
_SWEEP_ADVISORY_LOCK_KEY = 2**40 + 134


async def _claim_and_execute(
    session_factory, storage, settings, worker_id: str, stop_event: asyncio.Event | None = None
) -> bool:
    """Claim one queued run (if any) and drive it to completion. Each call
    opens its own session/repositories, scoped to just this run - a run's
    DB work happens on one connection, held for as long as `execute` takes
    (potentially the whole CLI run), never shared across concurrent slots.

    `stop_event`, when given, is passed through to `GenerationService.
    execute` as its `shutdown_event` - on SIGTERM, this lets a run already
    in flight have its CLI subprocess torn down and handed back to the
    queue right away instead of blocking `execute()` (and this whole slot)
    until it would otherwise finish, which used to leave the container
    running well past compose's `stop_grace_period` and get SIGKILLed with
    the run stuck `running` (issue #52)."""
    async with session_factory() as session:
        run = await SqlAlchemyRunQueue(session).claim(worker_id)
    if run is None:
        return False

    logger.info("claimed run %s (project %s)", run.id, run.project_id)

    async def renew_lease(run_id: uuid.UUID, lease_holder: str | None) -> bool:
        # Its own session: the lease is renewed beside the run's work, which holds `session`.
        async with session_factory() as lease_session:
            return await SqlAlchemyRunQueue(lease_session).heartbeat(run_id, lease_holder)

    async with session_factory() as session:
        service = GenerationService(
            run_repository=SqlAlchemyRunRepository(session),
            run_event_repository=SqlAlchemyRunEventRepository(session),
            run_queue=SqlAlchemyRunQueue(session),
            project_repository=SqlAlchemyProjectRepository(session),
            outline_repository=SqlAlchemyOutlineRepository(session),
            source_repository=SqlAlchemySourceRepository(session),
            file_repository=SqlAlchemyFileRepository(session),
            file_storage=storage,
            run_artifact_repository=SqlAlchemyRunArtifactRepository(session),
            settings=settings,
            worker_id=worker_id,
            user_repository=SqlAlchemyUserRepository(session),
            comment_repository=SqlAlchemyCommentRepository(session),
            figure_repository=SqlAlchemySourceFigureRepository(session),
            renew_lease=renew_lease,
            access_repository=SqlAlchemyAccessRepository(session),
            notifier=Notifier(SqlAlchemyNotificationRepository(session), settings),
            provenance=SqlAlchemyProvenanceRepository(session),
            digests=SqlAlchemyDigestRepository(session),
        )
        try:
            finished = await service.execute(run, shutdown_event=stop_event)
            logger.info("run %s finished: status=%s exit_code=%s", finished.id, finished.status.value, finished.exit_code)
        except Exception:  # noqa: BLE001 - keep the slot alive for the next run
            logger.exception("run %s raised an unhandled error", run.id)
    return True


def _dialect_name(bind) -> str:
    dialect = getattr(bind, "dialect", None)
    return dialect.name if dialect is not None else "postgresql"


async def _run_housekeeping_sweeps(
    engine: AsyncEngine, session_factory, settings, registry: SourceJobRegistry
) -> None:
    """Requeue stale runs, recover stale source jobs and sweep stale/orphaned
    work directories - issue #134 phase 3: with `replicas: 5`
    (`WORKER_CONCURRENCY=1` each), every pod used to run this every cycle,
    all five racing the same rows/directories. Each sweep already tolerates that on its own
    (`requeue_stale` is a guarded `UPDATE`, both `rmtree` calls pass
    `ignore_errors=True`), so this was wasted work, not a correctness bug -
    a `pg_try_advisory_lock`/`pg_advisory_unlock` pair (Postgres only;
    sqlite has no advisory locks and the test suite never drives this
    concurrently anyway) lets exactly one replica actually run the sweep
    per cycle; the rest see the lock held, skip this cycle, and try again
    next poll.

    The lock is held on its own dedicated Core `Connection`
    (`engine.connect()`), obtained once and kept open for this whole call -
    deliberately *not* one of the ORM `AsyncSession`s the sweeps use
    below. A first version of this held the lock on an `AsyncSession` and
    called it "session-scoped" to distinguish it from `pg_advisory_xact_
    lock`, but an ORM `Session.commit()` (which `requeue_stale` calls
    internally) returns its checked-out connection to the pool - the next
    statement on that same `Session` can transparently reacquire a
    *different* physical connection once the pool holds more than one idle
    connection (exactly the shape `WORKER_CONCURRENCY>1` warms up), at
    which point `pg_advisory_unlock` executes on the wrong connection,
    returns `false`, and the lock leaks on the original one until that
    pooled connection is eventually closed - permanently starving every
    other replica's housekeeping (issue #134 review). A plain `Connection`
    has no such rebinding: it owns one physical connection for its entire
    `async with` block, so the lock and its eventual unlock are
    guaranteed to hit the same backend. Each sweep keeps its own
    independent `session_factory()` session/transaction (as before this
    lock existed) rather than sharing `engine.connect()`'s connection too -
    otherwise a DB error in one sweep leaves that shared transaction
    aborted, silently failing the sweeps after it *and* the final unlock
    (also issue #134 review)."""
    async with engine.connect() as lock_conn:
        is_postgres = _dialect_name(lock_conn) == "postgresql"
        if is_postgres:
            acquired = await lock_conn.scalar(
                text("SELECT pg_try_advisory_lock(:key)"), {"key": _SWEEP_ADVISORY_LOCK_KEY}
            )
            if not acquired:
                return
        try:
            try:
                async with session_factory() as session:
                    requeued = await SqlAlchemyRunQueue(session).requeue_stale(settings.worker_stale_s)
                if requeued:
                    logger.info("requeued %s stale run(s)", requeued)
            except Exception:  # noqa: BLE001
                logger.exception("housekeeping: error while requeuing stale runs")

            try:
                async with session_factory() as session:
                    queue = SqlAlchemySourceJobQueue(session)
                    recovered = await queue.recover_stale(
                        settings.source_job_stale_s,
                        backoff_base_s=settings.source_job_backoff_base_s,
                    )
                    unknown = await queue.cancel_unknown_kinds(
                        registry.kinds, settings.source_job_unknown_kind_cancel_h * 3600
                    )
                    pruned = await queue.prune_finished(
                        settings.source_job_retention_days * 86400
                    )
                if recovered.requeued or recovered.failed or unknown or pruned:
                    logger.info(
                        "source jobs: %s stale requeued, %s failed at the attempt cap, "
                        "%s of unknown kinds cancelled, %s old pruned",
                        recovered.requeued,
                        recovered.failed,
                        unknown,
                        pruned,
                    )
            except Exception:  # noqa: BLE001
                logger.exception("housekeeping: error while sweeping source jobs")

            try:
                async with session_factory() as session:
                    removed = await sweep_stale_work_dirs(
                        SqlAlchemyRunRepository(session), settings.runs_retention_days
                    )
                if removed:
                    logger.info("removed %s stale work dir(s)", removed)
            except Exception:  # noqa: BLE001
                logger.exception("housekeeping: error while sweeping stale work dirs")

            try:
                async with session_factory() as session:
                    orphaned = await sweep_orphaned_work_dirs(
                        SqlAlchemyRunRepository(session), settings.runs_dir
                    )
                if orphaned:
                    logger.info("removed %s orphaned work dir(s)", orphaned)
            except Exception:  # noqa: BLE001
                logger.exception("housekeeping: error while sweeping orphaned work dirs")

            try:
                async with session_factory() as session:
                    expired = await prune_notifications(
                        SqlAlchemyNotificationRepository(session), settings
                    )
                if expired:
                    logger.info("deleted %s expired notification(s)", expired)
            except Exception:  # noqa: BLE001
                logger.exception("housekeeping: error while pruning notifications")
        finally:
            if is_postgres:
                try:
                    await lock_conn.execute(
                        text("SELECT pg_advisory_unlock(:key)"), {"key": _SWEEP_ADVISORY_LOCK_KEY}
                    )
                    await lock_conn.commit()
                except Exception:  # noqa: BLE001 - best-effort; a dead connection
                    # releases every session-level advisory lock it held on
                    # the Postgres side regardless (issue #134 review), so a
                    # failure to unlock explicitly here is not a permanent
                    # leak - just noisier than a clean release.
                    logger.exception("housekeeping: failed to release the advisory lock")


async def _wait_or_stop(stop_event: asyncio.Event, timeout_s: float) -> None:
    try:
        await asyncio.wait_for(stop_event.wait(), timeout=timeout_s)
    except asyncio.TimeoutError:
        pass


def _cancellation_is_real(stop_event: asyncio.Event) -> bool:
    """For an `except asyncio.CancelledError` in a loop: True when the loop
    itself is being stopped or cancelled (re-raise), False for a stray
    CancelledError leaked out of the work it ran (log it and keep the loop -
    and with it `main()`'s `gather` and every other slot - alive)."""
    task = asyncio.current_task()
    return stop_event.is_set() or (task is not None and task.cancelling() > 0)


async def _worker_slot(
    slot: int, session_factory, storage, settings, stop_event: asyncio.Event
) -> None:
    worker_id = f"{WORKER_ID}:{slot}"
    while not stop_event.is_set():
        try:
            claimed = await _claim_and_execute(session_factory, storage, settings, worker_id, stop_event)
        except asyncio.CancelledError:
            if _cancellation_is_real(stop_event):
                raise
            logger.exception("worker slot %s: stray cancellation", slot)
            claimed = False
        except Exception:  # noqa: BLE001 - a claim/DB hiccup shouldn't kill the slot
            logger.exception("worker slot %s: error while polling/claiming", slot)
            claimed = False
        if not claimed and not stop_event.is_set():
            await _wait_or_stop(stop_event, settings.worker_poll_interval_s)


async def _source_job_slot(
    slot: int,
    session_factory,
    storage,
    settings,
    registry: SourceJobRegistry,
    stop_event: asyncio.Event,
) -> None:
    """Issue #175: runs upload-time source jobs, independently of the run
    slots. On shutdown the job in flight is handed back to the queue without
    using up its attempt (`SourceJobRunner`)."""
    runner = SourceJobRunner(
        session_factory, storage, settings, registry, worker_id=f"{WORKER_ID}:jobs:{slot}"
    )
    while not stop_event.is_set():
        try:
            claimed = await runner.run_next(stop_event)
        except asyncio.CancelledError:
            if _cancellation_is_real(stop_event):
                raise
            logger.exception("source job slot %s: stray cancellation", slot)
            claimed = False
        except Exception:  # noqa: BLE001 - a claim/DB hiccup shouldn't kill the loop
            logger.exception("source job slot %s: error while polling/running", slot)
            claimed = False
        if not claimed and not stop_event.is_set():
            await _wait_or_stop(stop_event, settings.source_job_poll_interval_s)


async def _housekeeping_loop(
    engine: AsyncEngine,
    session_factory,
    settings,
    registry: SourceJobRegistry,
    stop_event: asyncio.Event,
) -> None:
    """One per replica, every poll interval, whether or not its slots are busy
    (a replica whose only slot runs a six-hour book still recovers a lost
    source job); the advisory lock inside `_run_housekeeping_sweeps` lets one
    replica at a time actually sweep."""
    while not stop_event.is_set():
        try:
            await _run_housekeeping_sweeps(engine, session_factory, settings, registry)
        except asyncio.CancelledError:
            if _cancellation_is_real(stop_event):
                raise
            logger.exception("housekeeping: stray cancellation")
        except Exception:  # noqa: BLE001 - a lock/DB hiccup shouldn't kill the loop
            logger.exception("housekeeping: error while running the sweeps")
        await _wait_or_stop(stop_event, settings.worker_poll_interval_s)


async def main() -> None:
    settings = get_settings()
    registry = default_registry()
    source_job_concurrency = settings.source_job_concurrency if registry.kinds else 0
    logger.info(
        "worker starting: id=%s concurrency=%s source_job_concurrency=%s (kinds: %s) "
        "poll_interval=%ss",
        WORKER_ID,
        settings.worker_concurrency,
        source_job_concurrency,
        ", ".join(registry.kinds) or "none",
        settings.worker_poll_interval_s,
    )

    engine = get_engine()
    session_factory = get_sessionmaker()
    storage = S3FileStorage(settings)

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except NotImplementedError:  # pragma: no cover - non-POSIX fallback
            pass

    tasks = [
        _worker_slot(slot, session_factory, storage, settings, stop_event)
        for slot in range(max(1, settings.worker_concurrency))
    ]
    tasks += [
        _source_job_slot(slot, session_factory, storage, settings, registry, stop_event)
        for slot in range(source_job_concurrency)
    ]
    tasks.append(_housekeeping_loop(engine, session_factory, settings, registry, stop_event))
    if settings.book_index_enabled:
        # Issue #292: the passage index behind search in the book (one replica at a time works).
        tasks.append(BookIndexer(engine, session_factory, settings).run(stop_event))
    await asyncio.gather(*tasks)
    logger.info("worker stopped")


if __name__ == "__main__":
    # The worker holds every secret of the deployment and runs LuaLaTeX/LibreOffice on user content.
    hide_environment()
    asyncio.run(main())
