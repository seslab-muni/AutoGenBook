"""Unit tests for the worker loop (`api/worker/__main__.py`), which had zero
coverage (issue #71). These mock every repository/service the loop touches
(a fake run queue, a fake `GenerationService`) rather than exercising a real
database or CLI subprocess - `tests/api/test_generation_service.py` already
covers `GenerationService.execute` itself end to end against a fake CLI.
"""

from __future__ import annotations

import asyncio
import os
import signal
import uuid
from datetime import datetime, timezone

import pytest

import api.worker.__main__ as worker_main
from api.core.settings import Settings
from api.domain.models import Run, RunKind, RunOptions, RunStatus
from api.application.source_jobs import SourceJobRegistry
from api.infrastructure.queue.source_jobs import StaleRecovery

_REGISTRY = SourceJobRegistry()


def _settings(**overrides) -> Settings:
    defaults = dict(
        worker_concurrency=1,
        worker_poll_interval_s=0.01,
        worker_stale_s=300,
        runs_retention_days=30,
    )
    defaults.update(overrides)
    return Settings(**defaults)


def _make_run(**overrides) -> Run:
    now = datetime.now(timezone.utc)
    defaults = dict(
        id=uuid.uuid4(),
        project_id=uuid.uuid4(),
        kind=RunKind.full,
        status=RunStatus.running,
        options=RunOptions(outline="generate"),
        base_run_id=None,
        target_node_id=None,
        target_node_previous_status=None,
        work_dir="/tmp/run",
        exit_code=None,
        error=None,
        cancel_requested=False,
        locked_by="worker-1",
        heartbeat_at=now,
        queued_at=now,
        started_at=now,
        finished_at=None,
        total_tokens=None,
        total_cost_usd=None,
    )
    defaults.update(overrides)
    return Run(**defaults)


class _FakeSession:
    """Stands in for an `AsyncSession`: the repositories the worker
    constructs around it (`SqlAlchemyRunRepository(session)`, etc.) just
    store the reference without touching it, since `GenerationService`
    itself (and, for the sweeps, the run queue/repository) is monkeypatched
    out in every test below."""

    async def __aenter__(self) -> "_FakeSession":
        return self

    async def __aexit__(self, *exc_info: object) -> bool:
        return False


def _fake_session_factory() -> _FakeSession:
    return _FakeSession()


class _FakeDialect:
    def __init__(self, name: str) -> None:
        self.name = name


class _FakeConnection:
    """Stands in for the Core `Connection` `_run_housekeeping_sweeps` gets
    from `engine.connect()` to hold the housekeeping advisory lock on -
    deliberately a *separate* fake from `_FakeSession` above, matching the
    real code's split between the lock's own dedicated connection and the
    ORM sessions the three sweeps use (issue #134 review: the first version
    of this held the lock on an `AsyncSession`, whose internal `commit()`
    calls can transparently swap out the underlying pooled connection -
    exactly the bug this split fixes)."""

    def __init__(self, dialect_name: str = "sqlite", *, lock_acquired: bool = True) -> None:
        self.dialect = _FakeDialect(dialect_name)
        self.lock_acquired = lock_acquired
        self.scalar_calls: list[str] = []
        self.execute_calls: list[str] = []
        self.commit_calls = 0

    async def __aenter__(self) -> "_FakeConnection":
        return self

    async def __aexit__(self, *exc_info: object) -> bool:
        return False

    async def scalar(self, stmt, params=None):
        self.scalar_calls.append(str(stmt))
        return self.lock_acquired

    async def execute(self, stmt, params=None):
        self.execute_calls.append(str(stmt))

    async def commit(self) -> None:
        self.commit_calls += 1


class _FakeEngine:
    def __init__(self, connection: _FakeConnection) -> None:
        self._connection = connection

    def connect(self) -> _FakeConnection:
        return self._connection


def _fake_engine(dialect_name: str = "sqlite", *, lock_acquired: bool = True) -> _FakeEngine:
    """Default `sqlite` dialect - `_run_housekeeping_sweeps`'s advisory-lock
    path is Postgres-only, so with this every test below except the ones
    specifically exercising the lock gets the same "sweeps just run
    unconditionally, no lock involved" behavior sqlite has in reality."""
    return _FakeEngine(_FakeConnection(dialect_name, lock_acquired=lock_acquired))


class _FakeRunQueue:
    def __init__(self, claim_return: Run | None = None, requeue_return: int = 0) -> None:
        self.claim_return = claim_return
        self.requeue_return = requeue_return
        self.requeue_exception: Exception | None = None
        self.claim_calls: list[str] = []
        self.requeue_calls: list[float] = []

    async def claim(self, worker_id: str) -> Run | None:
        self.claim_calls.append(worker_id)
        return self.claim_return

    async def requeue_stale(self, older_than_s: float) -> int:
        self.requeue_calls.append(older_than_s)
        if self.requeue_exception is not None:
            raise self.requeue_exception
        return self.requeue_return


class _FakeGenerationService:
    def __init__(
        self, execute_result: Run | None = None, execute_exception: Exception | None = None
    ) -> None:
        self.execute_result = execute_result
        self.execute_exception = execute_exception
        self.executed_runs: list[Run] = []
        self.shutdown_events: list = []

    async def execute(self, run: Run, *, shutdown_event=None) -> Run:
        self.executed_runs.append(run)
        self.shutdown_events.append(shutdown_event)
        if self.execute_exception is not None:
            raise self.execute_exception
        return self.execute_result if self.execute_result is not None else run


def _patch_queue(monkeypatch: pytest.MonkeyPatch, fake_queue: _FakeRunQueue) -> None:
    monkeypatch.setattr(worker_main, "SqlAlchemyRunQueue", lambda session: fake_queue)


def _patch_service(monkeypatch: pytest.MonkeyPatch, fake_service: _FakeGenerationService) -> None:
    monkeypatch.setattr(worker_main, "GenerationService", lambda **kwargs: fake_service)


class _FakeSourceJobQueue:
    def __init__(self) -> None:
        self.recover_calls: list[tuple[float, float]] = []

        self.unknown_calls: list[tuple[tuple[str, ...], float]] = []
        self.prune_calls: list[float] = []

    async def recover_stale(self, older_than_s: float, *, backoff_base_s: float) -> StaleRecovery:
        self.recover_calls.append((older_than_s, backoff_base_s))
        return StaleRecovery()

    async def cancel_unknown_kinds(self, known_kinds, older_than_s: float) -> int:
        self.unknown_calls.append((tuple(known_kinds), older_than_s))
        return 0

    async def prune_finished(self, older_than_s: float) -> int:
        self.prune_calls.append(older_than_s)
        return 0


def _patch_source_job_queue(monkeypatch: pytest.MonkeyPatch) -> _FakeSourceJobQueue:
    fake = _FakeSourceJobQueue()
    monkeypatch.setattr(worker_main, "SqlAlchemySourceJobQueue", lambda session: fake)
    return fake


# --------------------------------------------------------------------------
# _claim_and_execute
# --------------------------------------------------------------------------


async def test_claim_and_execute_returns_false_when_queue_empty(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_queue = _FakeRunQueue(claim_return=None)
    fake_service = _FakeGenerationService()
    _patch_queue(monkeypatch, fake_queue)
    _patch_service(monkeypatch, fake_service)

    claimed = await worker_main._claim_and_execute(
        _fake_session_factory, storage=None, settings=_settings(), worker_id="w:0"
    )

    assert claimed is False
    assert fake_queue.claim_calls == ["w:0"]
    assert fake_service.executed_runs == []


async def test_claim_and_execute_runs_service_and_returns_true(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run = _make_run()
    fake_queue = _FakeRunQueue(claim_return=run)
    fake_service = _FakeGenerationService(execute_result=_make_run(status=RunStatus.succeeded))
    _patch_queue(monkeypatch, fake_queue)
    _patch_service(monkeypatch, fake_service)

    claimed = await worker_main._claim_and_execute(
        _fake_session_factory, storage=None, settings=_settings(), worker_id="w:0"
    )

    assert claimed is True
    assert fake_service.executed_runs == [run]


async def test_claim_and_execute_passes_stop_event_through_as_shutdown_event(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Regression for issue #52: `execute` needs the slot's `stop_event` to
    tear an in-flight CLI subprocess down promptly on SIGTERM instead of
    blocking the whole slot until the run finishes on its own - which
    means `_claim_and_execute` must actually forward it."""
    run = _make_run()
    fake_queue = _FakeRunQueue(claim_return=run)
    fake_service = _FakeGenerationService(execute_result=_make_run(status=RunStatus.succeeded))
    _patch_queue(monkeypatch, fake_queue)
    _patch_service(monkeypatch, fake_service)

    stop_event = asyncio.Event()

    claimed = await worker_main._claim_and_execute(
        _fake_session_factory, storage=None, settings=_settings(), worker_id="w:0",
        stop_event=stop_event,
    )

    assert claimed is True
    assert fake_service.shutdown_events == [stop_event]


async def test_claim_and_execute_swallows_service_exception_but_still_returns_true(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run = _make_run()
    fake_queue = _FakeRunQueue(claim_return=run)
    fake_service = _FakeGenerationService(execute_exception=RuntimeError("boom"))
    _patch_queue(monkeypatch, fake_queue)
    _patch_service(monkeypatch, fake_service)

    # A run was claimed (and would otherwise be stuck locked-but-unattended)
    # even though `execute` blew up, so the slot must not raise - it keeps
    # polling for the next run instead of dying.
    claimed = await worker_main._claim_and_execute(
        _fake_session_factory, storage=None, settings=_settings(), worker_id="w:0"
    )

    assert claimed is True
    assert fake_service.executed_runs == [run]


# --------------------------------------------------------------------------
# _worker_slot
# --------------------------------------------------------------------------


async def test_worker_slot_stops_immediately_when_stop_event_already_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = []

    async def _fake_claim_and_execute(*args, **kwargs):
        calls.append(1)
        return False

    monkeypatch.setattr(worker_main, "_claim_and_execute", _fake_claim_and_execute)
    stop_event = asyncio.Event()
    stop_event.set()

    await worker_main._worker_slot(0, _fake_session_factory, None, _settings(), stop_event)

    assert calls == []


async def test_worker_slot_never_sweeps(monkeypatch: pytest.MonkeyPatch) -> None:
    """Housekeeping has its own loop (`_housekeeping_loop`), so an idle slot
    only polls."""

    async def _fail_if_called(*args, **kwargs):
        raise AssertionError("a run slot must not run the housekeeping sweeps")

    monkeypatch.setattr(worker_main, "_run_housekeeping_sweeps", _fail_if_called)
    stop_event = asyncio.Event()

    async def _fake_claim_and_execute(*args, **kwargs):
        stop_event.set()
        return False

    monkeypatch.setattr(worker_main, "_claim_and_execute", _fake_claim_and_execute)

    await worker_main._worker_slot(0, _fake_session_factory, None, _settings(), stop_event)


async def test_worker_slot_claims_repeatedly_until_stop_event(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stop_event = asyncio.Event()
    call_count = 0

    async def _fake_claim_and_execute(*args, **kwargs):
        nonlocal call_count
        call_count += 1
        if call_count >= 3:
            stop_event.set()
        return True

    monkeypatch.setattr(worker_main, "_claim_and_execute", _fake_claim_and_execute)

    await worker_main._worker_slot(0, _fake_session_factory, None, _settings(), stop_event)

    assert call_count == 3


# --------------------------------------------------------------------------
# _source_job_slot: a stray CancelledError must not end the loop (or main())
# --------------------------------------------------------------------------


class _ScriptedRunner:
    def __init__(self, outcomes: list) -> None:
        self.outcomes = outcomes
        self.calls = 0

    async def run_next(self, stop_event: asyncio.Event) -> bool:
        self.calls += 1
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        if outcome == "stop":
            stop_event.set()
            return False
        return outcome


async def test_source_job_slot_survives_a_stray_cancellation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runner = _ScriptedRunner([asyncio.CancelledError(), RuntimeError("db"), True, "stop"])
    monkeypatch.setattr(worker_main, "SourceJobRunner", lambda *args, **kwargs: runner)

    await worker_main._source_job_slot(
        0, _fake_session_factory, None, _settings(), _REGISTRY, asyncio.Event()
    )

    assert runner.calls == 4


async def test_source_job_slot_reraises_cancellation_while_stopping(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stop_event = asyncio.Event()

    class _CancelledWhileStopping:
        async def run_next(self, stop: asyncio.Event) -> bool:
            stop.set()
            raise asyncio.CancelledError()

    monkeypatch.setattr(
        worker_main, "SourceJobRunner", lambda *args, **kwargs: _CancelledWhileStopping()
    )
    with pytest.raises(asyncio.CancelledError):
        await worker_main._source_job_slot(
            0, _fake_session_factory, None, _settings(), _REGISTRY, stop_event
        )


async def test_source_job_slot_can_still_be_cancelled(monkeypatch: pytest.MonkeyPatch) -> None:
    started = asyncio.Event()

    class _Blocking:
        async def run_next(self, stop: asyncio.Event) -> bool:
            started.set()
            await asyncio.Event().wait()
            return True

    monkeypatch.setattr(worker_main, "SourceJobRunner", lambda *args, **kwargs: _Blocking())
    task = asyncio.create_task(
        worker_main._source_job_slot(
            0, _fake_session_factory, None, _settings(), _REGISTRY, asyncio.Event()
        )
    )
    await asyncio.wait_for(started.wait(), 5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 5)


async def test_worker_slot_survives_a_stray_cancellation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stop_event = asyncio.Event()
    calls = 0

    async def _fake_claim_and_execute(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise asyncio.CancelledError()
        stop_event.set()
        return True

    monkeypatch.setattr(worker_main, "_claim_and_execute", _fake_claim_and_execute)
    await worker_main._worker_slot(0, _fake_session_factory, None, _settings(), stop_event)
    assert calls == 2


# --------------------------------------------------------------------------
# _housekeeping_loop
# --------------------------------------------------------------------------


async def test_housekeeping_loop_sweeps_every_cycle_until_stopped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stop_event = asyncio.Event()
    cycles = 0

    async def _fake_sweeps(engine, session_factory, settings, registry):
        nonlocal cycles
        cycles += 1
        if cycles == 2:
            stop_event.set()

    monkeypatch.setattr(worker_main, "_run_housekeeping_sweeps", _fake_sweeps)

    await worker_main._housekeeping_loop(
        _fake_engine(), _fake_session_factory, _settings(), _REGISTRY, stop_event
    )

    assert cycles == 2


async def test_housekeeping_loop_survives_a_failing_cycle(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stop_event = asyncio.Event()
    cycles = 0

    async def _flaky_sweeps(engine, session_factory, settings, registry):
        nonlocal cycles
        cycles += 1
        if cycles == 1:
            raise RuntimeError("lock connection refused")
        stop_event.set()

    monkeypatch.setattr(worker_main, "_run_housekeeping_sweeps", _flaky_sweeps)

    await worker_main._housekeeping_loop(
        _fake_engine(), _fake_session_factory, _settings(), _REGISTRY, stop_event
    )

    assert cycles == 2


async def test_housekeeping_sweeps_requeue_stale_runs_and_sweep_work_dirs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_queue = _FakeRunQueue(claim_return=None, requeue_return=2)
    _patch_queue(monkeypatch, fake_queue)
    fake_jobs = _patch_source_job_queue(monkeypatch)
    sweep_calls: list[float] = []
    orphan_calls: list[str] = []

    async def _fake_sweep(run_repository, retention_days):
        sweep_calls.append(retention_days)
        return 1

    async def _fake_orphan_sweep(run_repository, runs_dir):
        orphan_calls.append(runs_dir)
        return 1

    monkeypatch.setattr(worker_main, "sweep_stale_work_dirs", _fake_sweep)
    monkeypatch.setattr(worker_main, "sweep_orphaned_work_dirs", _fake_orphan_sweep)

    await worker_main._run_housekeeping_sweeps(
        _fake_engine(), _fake_session_factory, _settings(runs_dir="/app/runs"), _REGISTRY
    )

    assert fake_queue.requeue_calls == [300]
    assert fake_jobs.recover_calls == [(120.0, 30.0)]
    assert fake_jobs.unknown_calls == [((), 24 * 3600)]
    assert fake_jobs.prune_calls == [30 * 86400]
    assert sweep_calls == [30]
    assert orphan_calls == ["/app/runs"]


async def test_housekeeping_sweeps_survive_requeue_stale_exception(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_queue = _FakeRunQueue(claim_return=None)
    fake_queue.requeue_exception = RuntimeError("db hiccup")
    _patch_queue(monkeypatch, fake_queue)
    fake_jobs = _patch_source_job_queue(monkeypatch)
    sweep_calls: list[int] = []

    async def _fake_sweep(run_repository, retention_days):
        sweep_calls.append(1)
        return 0

    monkeypatch.setattr(worker_main, "sweep_stale_work_dirs", _fake_sweep)
    monkeypatch.setattr(worker_main, "sweep_orphaned_work_dirs", _fake_sweep)

    # Must not raise even though `requeue_stale` blew up - and the later
    # sweeps (each on its own independent session) still run, since each
    # sweep is deliberately kept on a separate transaction from the others
    # (issue #134 review: sharing one transaction meant a failure here would
    # abort it, silently failing every sweep after it too, not just this one).
    await worker_main._run_housekeeping_sweeps(_fake_engine(), _fake_session_factory, _settings(), _REGISTRY)

    assert len(fake_jobs.recover_calls) == 1
    assert sweep_calls == [1, 1]


# --------------------------------------------------------------------------
# _run_housekeeping_sweeps: the housekeeping advisory lock (issue #134 phase 3)
# --------------------------------------------------------------------------


async def test_housekeeping_sweeps_skip_when_advisory_lock_not_acquired(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Another replica already holds the housekeeping lock this cycle -
    this replica must not touch the DB/filesystem at all, not even attempt
    the unlock (it never acquired anything to release)."""
    fake_queue = _FakeRunQueue(claim_return=None, requeue_return=5)
    _patch_queue(monkeypatch, fake_queue)
    _patch_source_job_queue(monkeypatch)

    async def _fail_if_called(*args, **kwargs):
        raise AssertionError("sweeps must not run when another replica holds the lock")

    monkeypatch.setattr(worker_main, "sweep_stale_work_dirs", _fail_if_called)
    monkeypatch.setattr(worker_main, "sweep_orphaned_work_dirs", _fail_if_called)

    engine = _fake_engine("postgresql", lock_acquired=False)

    await worker_main._run_housekeeping_sweeps(engine, _fake_session_factory, _settings(), _REGISTRY)

    conn = engine._connection
    assert fake_queue.requeue_calls == []
    assert conn.scalar_calls == ["SELECT pg_try_advisory_lock(:key)"]
    assert conn.execute_calls == []
    assert conn.commit_calls == 0


async def test_housekeeping_sweeps_run_and_unlock_when_lock_acquired(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_queue = _FakeRunQueue(claim_return=None, requeue_return=3)
    _patch_queue(monkeypatch, fake_queue)
    _patch_source_job_queue(monkeypatch)

    stale_calls: list[float] = []
    orphan_calls: list[str] = []

    async def _fake_stale_sweep(run_repository, retention_days):
        stale_calls.append(retention_days)
        return 0

    async def _fake_orphan_sweep(run_repository, runs_dir):
        orphan_calls.append(runs_dir)
        return 0

    monkeypatch.setattr(worker_main, "sweep_stale_work_dirs", _fake_stale_sweep)
    monkeypatch.setattr(worker_main, "sweep_orphaned_work_dirs", _fake_orphan_sweep)

    engine = _fake_engine("postgresql", lock_acquired=True)

    await worker_main._run_housekeeping_sweeps(engine, _fake_session_factory, _settings(), _REGISTRY)

    conn = engine._connection
    assert fake_queue.requeue_calls == [300]
    assert stale_calls == [30]
    assert orphan_calls == ["/app/runs"]
    assert conn.execute_calls == ["SELECT pg_advisory_unlock(:key)"]
    assert conn.commit_calls == 1


async def test_housekeeping_sweeps_still_unlock_when_a_sweep_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Issue #134 review: with each sweep on its own independent session,
    one sweep raising must not poison the lock connection's own
    transaction - the unlock (on that separate connection) still has to
    fire, or the lock leaks until this replica's connection dies."""
    fake_queue = _FakeRunQueue(claim_return=None)
    fake_queue.requeue_exception = RuntimeError("db hiccup")
    _patch_queue(monkeypatch, fake_queue)
    _patch_source_job_queue(monkeypatch)

    orphan_calls: list[str] = []

    async def _fake_orphan_sweep(run_repository, runs_dir):
        orphan_calls.append(runs_dir)
        return 0

    async def _fail_sweep(run_repository, retention_days):
        raise RuntimeError("stale-sweep hiccup")

    monkeypatch.setattr(worker_main, "sweep_stale_work_dirs", _fail_sweep)
    monkeypatch.setattr(worker_main, "sweep_orphaned_work_dirs", _fake_orphan_sweep)

    engine = _fake_engine("postgresql", lock_acquired=True)

    await worker_main._run_housekeeping_sweeps(engine, _fake_session_factory, _settings(), _REGISTRY)

    conn = engine._connection
    # Both the requeue and the stale-dir sweep blew up, but the orphan sweep
    # (a separate try/except, its own session) still ran, and the lock was
    # still released.
    assert orphan_calls == ["/app/runs"]
    assert conn.execute_calls == ["SELECT pg_advisory_unlock(:key)"]
    assert conn.commit_calls == 1


async def test_housekeeping_sweeps_skip_the_lock_entirely_on_sqlite(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_queue = _FakeRunQueue(claim_return=None, requeue_return=1)
    _patch_queue(monkeypatch, fake_queue)
    _patch_source_job_queue(monkeypatch)

    async def _fake_sweep(run_repository, retention_days):
        return 0

    monkeypatch.setattr(worker_main, "sweep_stale_work_dirs", _fake_sweep)
    monkeypatch.setattr(worker_main, "sweep_orphaned_work_dirs", _fake_sweep)

    engine = _fake_engine("sqlite")

    await worker_main._run_housekeeping_sweeps(engine, _fake_session_factory, _settings(), _REGISTRY)

    conn = engine._connection
    assert fake_queue.requeue_calls == [300]
    assert conn.scalar_calls == []
    assert conn.execute_calls == []
    assert conn.commit_calls == 0


# --------------------------------------------------------------------------
# signal handling (`main()`)
# --------------------------------------------------------------------------


@pytest.mark.skipif(os.name != "posix", reason="signal handlers are POSIX-only here")
async def test_main_stops_gracefully_on_sigterm(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_queue = _FakeRunQueue(claim_return=None)
    _patch_queue(monkeypatch, fake_queue)
    _patch_source_job_queue(monkeypatch)

    async def _fake_sweep(*args, **kwargs):
        return 0

    monkeypatch.setattr(worker_main, "sweep_stale_work_dirs", _fake_sweep)
    monkeypatch.setattr(worker_main, "get_settings", lambda: _settings(worker_concurrency=2))
    monkeypatch.setattr(worker_main, "get_engine", lambda: _fake_engine())
    monkeypatch.setattr(worker_main, "get_sessionmaker", lambda: _fake_session_factory)
    monkeypatch.setattr(worker_main, "S3FileStorage", lambda settings: None)

    main_task = asyncio.create_task(worker_main.main())
    await asyncio.sleep(0.05)  # let both slots register their signal handlers and start polling
    os.kill(os.getpid(), signal.SIGTERM)

    # `main()` should return on its own once every slot notices `stop_event`
    # is set - a hang here means the signal handler (or the slot loop) is
    # broken.
    await asyncio.wait_for(main_task, timeout=5.0)
