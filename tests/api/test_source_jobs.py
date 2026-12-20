"""Upload-time source jobs (issue #175): the queue (`SqlAlchemySourceJobQueue`),
the runner the worker drives (`SourceJobRunner`), and the API surface (`jobs`
on `Source`, `POST .../sources/{id}/jobs`). Kinds are registered per test (the
`probe` kind); the production `bibliography` kind has its own tests
(`test_source_bibliography.py`)."""

from __future__ import annotations

import asyncio
import os
import threading
import time
import uuid
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from httpx import AsyncClient
from sqlalchemy import select, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from api.application.source_job_kinds import default_registry
from api.application.source_jobs import (
    UNEXPECTED_ERROR,
    UNSTORABLE_RESULT_ERROR,
    INTERRUPTED_ERROR,
    LeaseLost,
    PermanentSourceJobError,
    SourceJobError,
    SourceJobContext,
    SourceJobRegistry,
    SourceJobRunner,
)
from api.application.source_job_kinds import default_registry
from api.core.settings import Settings, get_settings
from api.domain.models import File, Source, SourceJob, SourceJobStatus
from api.infrastructure.db.models import ProjectRecord, SourceJobRecord
from api.infrastructure.queue.source_jobs import (
    MAX_BACKOFF_S,
    SqlAlchemySourceJobQueue,
    backoff_delay_s,
)
from api.infrastructure.storage.memory import InMemoryFileStorage
from api.presentation.routers.sources import get_source_job_registry

TEST_DATABASE_URL = os.getenv("TEST_DATABASE_URL", "sqlite+aiosqlite://")
requires_postgres = pytest.mark.skipif(
    not TEST_DATABASE_URL.startswith("postgresql"),
    reason="claim/enqueue race safety only holds under Postgres row locks",
)

PROJECT = {"title": "Widgets 101", "subtitle": "S", "authors": ["Ada"], "topic": "widgets"}
PDF_BYTES = b"%PDF-1.7 a test document"

Behaviour = Callable[[SourceJobContext], Awaitable[dict[str, Any] | None]]


async def _ok(ctx: SourceJobContext) -> dict[str, Any]:
    return {"ok": True}


class _Probe:
    """A test kind that applies to PDFs; `behaviour` is swapped per test."""

    kind = "probe"

    def __init__(self) -> None:
        self.behaviour: Behaviour = _ok

    def applies_to(self, source: Source, file: File) -> bool:
        return file.filename.lower().endswith(".pdf")

    async def run(self, ctx: SourceJobContext) -> dict[str, Any] | None:
        return await self.behaviour(ctx)


@pytest_asyncio.fixture
async def session_factory(isolated_session_factory):
    """Own connection per session: the runner heartbeats next to the handler."""
    yield isolated_session_factory


@pytest.fixture
def probe() -> _Probe:
    return _Probe()


@pytest.fixture
def registry(probe: _Probe) -> SourceJobRegistry:
    return SourceJobRegistry([probe])


@pytest.fixture(autouse=True)
def _register_test_kinds(app, registry: SourceJobRegistry) -> None:
    app.dependency_overrides[get_source_job_registry] = lambda: registry


def _settings(**overrides: Any) -> Settings:
    return get_settings().model_copy(update=overrides)


def _runner(
    session_factory: async_sessionmaker[AsyncSession],
    storage: InMemoryFileStorage,
    registry: SourceJobRegistry,
    worker_id: str = "worker-1",
    **settings: Any,
) -> SourceJobRunner:
    return SourceJobRunner(session_factory, storage, _settings(**settings), registry, worker_id)


async def _project(authed_client: AsyncClient) -> str:
    response = await authed_client.post("/api/v1/projects", json=PROJECT)
    assert response.status_code == 201, response.text
    return response.json()["id"]


async def _attach(
    authed_client: AsyncClient, project_id: str, filename: str = "paper.pdf", content: bytes = PDF_BYTES
) -> dict:
    upload = await authed_client.post(
        "/api/v1/files", files={"file": (filename, content, "application/octet-stream")}
    )
    assert upload.status_code == 201, upload.text
    response = await authed_client.post(
        f"/api/v1/projects/{project_id}/sources", json={"fileId": upload.json()["id"]}
    )
    assert response.status_code == 201, response.text
    return response.json()


async def _jobs(
    session_factory: async_sessionmaker[AsyncSession], source_id: str | uuid.UUID
) -> list[SourceJobRecord]:
    async with session_factory() as session:
        rows = await session.scalars(
            select(SourceJobRecord)
            .where(SourceJobRecord.source_id == uuid.UUID(str(source_id)))
            .order_by(SourceJobRecord.created_at)
        )
        return list(rows)


async def _only_job(
    session_factory: async_sessionmaker[AsyncSession], source_id: str | uuid.UUID
) -> SourceJobRecord:
    [job] = await _jobs(session_factory, source_id)
    return job


async def _with_queue(session_factory, call):
    async with session_factory() as session:
        return await call(SqlAlchemySourceJobQueue(session))


async def _claim(session_factory, worker_id: str = "worker-1", kinds=("probe",)) -> SourceJob | None:
    return await _with_queue(session_factory, lambda queue: queue.claim(worker_id, kinds))


async def _set(session_factory, job_id: uuid.UUID, **values: Any) -> None:
    async with session_factory() as session:
        await session.execute(
            update(SourceJobRecord).where(SourceJobRecord.id == job_id).values(**values)
        )
        await session.commit()


def _ago(seconds: float) -> datetime:
    return datetime.now(timezone.utc) - timedelta(seconds=seconds)


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


# --------------------------------------------------------------------------
# Registry
# --------------------------------------------------------------------------


async def test_registry_rejects_a_kind_registered_twice(probe: _Probe) -> None:
    with pytest.raises(ValueError, match="registered twice"):
        SourceJobRegistry([probe, _Probe()])


async def test_production_registry_kinds() -> None:
    assert default_registry().kinds == ("bibliography", "figures", "locators")


async def test_backoff_doubles_per_attempt_and_is_capped() -> None:
    assert [backoff_delay_s(n, 30) for n in (1, 2, 3)] == [30, 60, 120]
    assert backoff_delay_s(30, 30) == MAX_BACKOFF_S


# --------------------------------------------------------------------------
# Enqueue at upload, idempotency, API surface
# --------------------------------------------------------------------------


async def test_adding_a_source_enqueues_every_applying_kind(
    authed_client: AsyncClient, session_factory
) -> None:
    project_id = await _project(authed_client)
    pdf = await _attach(authed_client, project_id, "paper.pdf")
    txt = await _attach(authed_client, project_id, "notes.txt", b"plain")

    [job] = pdf["jobs"]
    assert job["kind"] == "probe"
    assert job["status"] == "queued"
    assert job["attempts"] == 0
    assert job["error"] is None
    assert job["maxAttempts"] == 3
    assert {"id", "availableAt", "updatedAt"} <= job.keys()
    assert txt["jobs"] == []
    assert await _jobs(session_factory, txt["id"]) == []

    listed = (await authed_client.get(f"/api/v1/projects/{project_id}/sources")).json()["items"]
    assert {item["name"]: len(item["jobs"]) for item in listed} == {"paper.pdf": 1, "notes.txt": 0}
    embedded = (await authed_client.get(f"/api/v1/projects/{project_id}")).json()["sources"]
    assert {item["name"]: len(item["jobs"]) for item in embedded} == {
        "paper.pdf": 1,
        "notes.txt": 0,
    }
    fetched = (await authed_client.get(f"/api/v1/projects/{project_id}/sources/{pdf['id']}")).json()
    assert fetched["jobs"] == pdf["jobs"]


async def test_enqueue_is_idempotent_while_a_job_is_active(
    authed_client: AsyncClient, session_factory
) -> None:
    project_id = await _project(authed_client)
    source = await _attach(authed_client, project_id)
    first = await _only_job(session_factory, source["id"])

    again = await authed_client.post(
        f"/api/v1/projects/{project_id}/sources/{source['id']}/jobs", json={"kind": "probe"}
    )
    assert again.status_code == 200, again.text
    assert again.json()["id"] == str(first.id)
    assert again.json()["status"] == "queued"

    claimed = await _claim(session_factory)
    assert claimed is not None and claimed.id == first.id
    while_running = await authed_client.post(
        f"/api/v1/projects/{project_id}/sources/{source['id']}/jobs", json={"kind": "probe"}
    )
    assert while_running.status_code == 200
    assert while_running.json()["status"] == "running"
    assert [job.id for job in await _jobs(session_factory, source["id"])] == [first.id]


async def test_reenqueue_after_a_terminal_job_creates_a_new_one(
    authed_client: AsyncClient, session_factory
) -> None:
    project_id = await _project(authed_client)
    source = await _attach(authed_client, project_id)
    job = await _claim(session_factory)
    assert job is not None
    await _set(session_factory, job.id, max_attempts=1)
    status = await _with_queue(
        session_factory,
        lambda queue: queue.fail(job.id, "worker-1", "boom", backoff_base_s=0),
    )
    assert status is SourceJobStatus.failed
    failed = (await authed_client.get(f"/api/v1/projects/{project_id}/sources/{source['id']}")).json()
    assert failed["jobs"][0]["status"] == "failed"
    assert failed["jobs"][0]["error"] == "boom"

    response = await authed_client.post(
        f"/api/v1/projects/{project_id}/sources/{source['id']}/jobs", json={"kind": "probe"}
    )
    assert response.status_code == 202
    body = response.json()
    assert body | {"id": None, "availableAt": None, "updatedAt": None} == {
        "id": None,
        "kind": "probe",
        "status": "queued",
        "attempts": 0,
        "maxAttempts": 3,
        "error": None,
        "note": None,
        "availableAt": None,
        "updatedAt": None,
    }
    assert body["id"] != str(job.id)
    rows = await _jobs(session_factory, source["id"])
    assert [row.status for row in rows] == ["failed", "queued"]
    latest = (await authed_client.get(f"/api/v1/projects/{project_id}/sources/{source['id']}")).json()
    assert [job["status"] for job in latest["jobs"]] == ["queued"]


async def test_reenqueue_rejects_unknown_and_inapplicable_kinds(authed_client: AsyncClient) -> None:
    project_id = await _project(authed_client)
    pdf = await _attach(authed_client, project_id, "paper.pdf")
    txt = await _attach(authed_client, project_id, "notes.txt", b"plain")
    base = f"/api/v1/projects/{project_id}/sources"

    unknown = await authed_client.post(f"{base}/{pdf['id']}/jobs", json={"kind": "figures"})
    assert unknown.status_code == 422
    assert "unknown" in unknown.json()["detail"]
    inapplicable = await authed_client.post(f"{base}/{txt['id']}/jobs", json={"kind": "probe"})
    assert inapplicable.status_code == 422
    assert "does not apply" in inapplicable.json()["detail"]
    missing = await authed_client.post(f"{base}/{uuid.uuid4()}/jobs", json={"kind": "probe"})
    assert missing.status_code == 404
    blank = await authed_client.post(f"{base}/{pdf['id']}/jobs", json={"kind": ""})
    assert blank.status_code == 422


async def test_source_list_query_count_stays_flat_with_jobs(
    authed_client: AsyncClient, count_statements
) -> None:
    project_id = await _project(authed_client)
    await _attach(authed_client, project_id, "one.pdf")
    with count_statements() as statements:
        response = await authed_client.get(f"/api/v1/projects/{project_id}/sources")
    assert response.status_code == 200
    baseline = len(statements)

    for i in range(6):
        await _attach(authed_client, project_id, f"more-{i}.pdf")
    with count_statements() as statements:
        response = await authed_client.get(f"/api/v1/projects/{project_id}/sources")
    assert all(len(item["jobs"]) == 1 for item in response.json()["items"])
    assert len(statements) == baseline


async def test_latest_job_per_kind_is_the_newest(authed_client: AsyncClient, session_factory) -> None:
    project_id = await _project(authed_client)
    source = await _attach(authed_client, project_id)
    old = await _only_job(session_factory, source["id"])
    await _set(session_factory, old.id, status="succeeded", created_at=_ago(60))
    newer, created = await _with_queue(
        session_factory,
        lambda queue: queue.enqueue(
            project_id=uuid.UUID(project_id),
            source_id=uuid.UUID(source["id"]),
            kind="probe",
            max_attempts=3,
        ),
    )
    latest = await _with_queue(
        session_factory, lambda queue: queue.latest_for_sources([uuid.UUID(source["id"])])
    )
    assert created
    assert [job.id for job in latest[uuid.UUID(source["id"])]] == [newer.id]


# --------------------------------------------------------------------------
# Claim / heartbeat / complete / fail / release
# --------------------------------------------------------------------------


async def test_claim_counts_an_attempt_and_leases_the_job(
    authed_client: AsyncClient, session_factory
) -> None:
    project_id = await _project(authed_client)
    source = await _attach(authed_client, project_id)

    job = await _claim(session_factory, "worker-1")
    assert job is not None
    assert job.status is SourceJobStatus.running
    assert job.attempts == 1
    assert job.locked_by == "worker-1"
    assert job.started_at is not None and job.heartbeat_at is not None
    assert await _claim(session_factory, "worker-2") is None
    assert str(job.source_id) == source["id"]


async def test_claim_only_takes_known_kinds_and_due_jobs(
    authed_client: AsyncClient, session_factory
) -> None:
    project_id = await _project(authed_client)
    source = await _attach(authed_client, project_id)
    job = await _only_job(session_factory, source["id"])

    assert await _claim(session_factory, kinds=("figures",)) is None
    assert await _claim(session_factory, kinds=()) is None
    await _set(session_factory, job.id, available_at=datetime.now(timezone.utc) + timedelta(hours=1))
    assert await _claim(session_factory) is None
    await _set(session_factory, job.id, available_at=_ago(1))
    assert await _claim(session_factory) is not None


async def test_heartbeat_and_complete_are_compare_and_set_on_the_lease(
    authed_client: AsyncClient, session_factory
) -> None:
    project_id = await _project(authed_client)
    await _attach(authed_client, project_id)
    job = await _claim(session_factory, "worker-1")
    assert job is not None

    assert await _with_queue(session_factory, lambda q: q.heartbeat(job.id, "worker-1"))
    assert not await _with_queue(session_factory, lambda q: q.heartbeat(job.id, "worker-2"))
    assert not await _with_queue(session_factory, lambda q: q.complete(job.id, "worker-2", {}))
    assert await _with_queue(session_factory, lambda q: q.complete(job.id, "worker-1", {"n": 1}))

    done = await _only_job(session_factory, job.source_id)
    assert done.status == "succeeded"
    assert done.result == {"n": 1}
    assert done.finished_at is not None
    assert not await _with_queue(session_factory, lambda q: q.heartbeat(job.id, "worker-1"))


async def test_failed_attempt_backs_off_then_fails_at_the_cap(
    authed_client: AsyncClient, session_factory
) -> None:
    project_id = await _project(authed_client)
    await _attach(authed_client, project_id)
    job = await _claim(session_factory)
    assert job is not None
    before = datetime.now(timezone.utc)

    status = await _with_queue(
        session_factory, lambda q: q.fail(job.id, "worker-1", "first", backoff_base_s=30)
    )
    assert status is SourceJobStatus.queued
    row = await _only_job(session_factory, job.source_id)
    assert (row.status, row.attempts, row.error, row.locked_by) == ("queued", 1, "first", None)
    assert _aware(row.available_at) >= before + timedelta(seconds=29)
    assert await _claim(session_factory) is None  # still backing off

    for attempt in (2, 3):
        await _set(session_factory, job.id, available_at=_ago(1))
        claimed = await _claim(session_factory)
        assert claimed is not None and claimed.attempts == attempt
        status = await _with_queue(
            session_factory,
            lambda q: q.fail(job.id, "worker-1", f"attempt {attempt}", backoff_base_s=30),
        )
    assert status is SourceJobStatus.failed
    row = await _only_job(session_factory, job.source_id)
    assert (row.status, row.attempts, row.error) == ("failed", 3, "attempt 3")
    assert row.finished_at is not None
    assert await _claim(session_factory) is None


async def test_fail_after_losing_the_lease_changes_nothing(
    authed_client: AsyncClient, session_factory
) -> None:
    project_id = await _project(authed_client)
    await _attach(authed_client, project_id)
    job = await _claim(session_factory, "worker-1")
    assert job is not None
    status = await _with_queue(
        session_factory, lambda q: q.fail(job.id, "worker-2", "late", backoff_base_s=0)
    )
    assert status is None
    assert (await _only_job(session_factory, job.source_id)).status == "running"


async def test_release_hands_the_job_back_without_using_an_attempt(
    authed_client: AsyncClient, session_factory
) -> None:
    project_id = await _project(authed_client)
    await _attach(authed_client, project_id)
    job = await _claim(session_factory, "worker-1")
    assert job is not None

    assert not await _with_queue(session_factory, lambda q: q.release(job.id, "worker-2"))
    assert await _with_queue(session_factory, lambda q: q.release(job.id, "worker-1"))
    row = await _only_job(session_factory, job.source_id)
    assert (row.status, row.attempts, row.locked_by, row.started_at) == ("queued", 0, None, None)
    again = await _claim(session_factory, "worker-2")
    assert again is not None and again.attempts == 1


# --------------------------------------------------------------------------
# Stale leases, deleted sources and projects
# --------------------------------------------------------------------------


async def test_stale_job_is_requeued_then_failed_at_the_cap(
    authed_client: AsyncClient, session_factory
) -> None:
    project_id = await _project(authed_client)
    await _attach(authed_client, project_id)
    job = await _claim(session_factory)
    assert job is not None
    long_ago = datetime.now(timezone.utc) - timedelta(minutes=10)

    fresh = await _with_queue(session_factory, lambda q: q.recover_stale(120, backoff_base_s=0))
    assert (fresh.requeued, fresh.failed) == (0, 0)

    await _set(session_factory, job.id, heartbeat_at=long_ago)
    recovered = await _with_queue(session_factory, lambda q: q.recover_stale(120, backoff_base_s=0))
    assert (recovered.requeued, recovered.failed) == (1, 0)
    row = await _only_job(session_factory, job.source_id)
    assert (row.status, row.attempts, row.locked_by) == ("queued", 1, None)
    assert "lost" in row.error
    # The old worker's late heartbeat does not resurrect its lease.
    assert not await _with_queue(session_factory, lambda q: q.heartbeat(job.id, "worker-1"))

    await _set(session_factory, job.id, attempts=2)
    again = await _claim(session_factory, "worker-2")
    assert again is not None and again.attempts == 3
    await _set(session_factory, job.id, heartbeat_at=long_ago)
    recovered = await _with_queue(session_factory, lambda q: q.recover_stale(120, backoff_base_s=0))
    assert (recovered.requeued, recovered.failed) == (0, 1)
    row = await _only_job(session_factory, job.source_id)
    assert row.status == "failed"
    assert row.error == "the worker running this job was lost (3 of 3 attempts)"


async def test_deleting_a_source_cancels_its_active_jobs(
    authed_client: AsyncClient, session_factory
) -> None:
    project_id = await _project(authed_client)
    queued = await _attach(authed_client, project_id, "a.pdf")
    running = await _attach(authed_client, project_id, "b.pdf")
    claimed = await _claim(session_factory)
    assert claimed is not None
    running_id = str(claimed.source_id)
    queued_id = queued["id"] if running_id == running["id"] else running["id"]

    for source_id in (queued_id, running_id):
        response = await authed_client.delete(f"/api/v1/projects/{project_id}/sources/{source_id}")
        assert response.status_code == 204
        assert (await _only_job(session_factory, source_id)).status == "cancelled"
    assert not await _with_queue(session_factory, lambda q: q.heartbeat(claimed.id, "worker-1"))


async def test_jobs_of_a_deleted_project_are_never_claimed_and_get_cancelled(
    authed_client: AsyncClient, session_factory
) -> None:
    project_id = await _project(authed_client)
    source = await _attach(authed_client, project_id)
    response = await authed_client.delete(f"/api/v1/projects/{project_id}")
    assert response.status_code == 204
    async with session_factory() as session:
        assert (await session.get(ProjectRecord, uuid.UUID(project_id))).deleted_at is not None

    assert await _claim(session_factory) is None
    await _with_queue(session_factory, lambda q: q.recover_stale(120, backoff_base_s=0))
    assert (await _only_job(session_factory, source["id"])).status == "cancelled"


# --------------------------------------------------------------------------
# SourceJobRunner (what the worker's source-job loop drives)
# --------------------------------------------------------------------------


async def test_runner_runs_the_handler_with_the_downloaded_file(
    authed_client: AsyncClient, session_factory, file_storage, registry, probe
) -> None:
    project_id = await _project(authed_client)
    source = await _attach(authed_client, project_id, "paper-one.pdf")
    seen: dict[str, Any] = {}

    async def behaviour(ctx: SourceJobContext) -> dict[str, Any]:
        await ctx.heartbeat()
        async with ctx.download() as path:
            seen.update(path=path, name=path.name, data=path.read_bytes())
        seen["project_id"] = ctx.project_id
        seen["source_id"] = ctx.source.id
        return {"bytes": len(seen["data"])}

    probe.behaviour = behaviour
    runner = _runner(session_factory, file_storage, registry)
    assert await runner.run_next(asyncio.Event()) is True
    assert await runner.run_next(asyncio.Event()) is False

    assert seen["name"] == "paper-one.pdf"
    assert seen["data"] == PDF_BYTES
    assert not Path(seen["path"]).exists()
    assert str(seen["project_id"]) == project_id
    assert str(seen["source_id"]) == source["id"]
    row = await _only_job(session_factory, source["id"])
    assert (row.status, row.attempts, row.result) == ("succeeded", 1, {"bytes": len(PDF_BYTES)})


async def test_runner_retries_a_failing_handler_up_to_the_cap(
    authed_client: AsyncClient, session_factory, file_storage, registry, probe
) -> None:
    project_id = await _project(authed_client)
    source = await _attach(authed_client, project_id)

    async def behaviour(ctx: SourceJobContext) -> None:
        raise RuntimeError("resolver unreachable")

    probe.behaviour = behaviour
    runner = _runner(session_factory, file_storage, registry, source_job_backoff_base_s=0)
    assert await runner.run_next(asyncio.Event()) is True
    row = await _only_job(session_factory, source["id"])
    assert (row.status, row.attempts, row.error) == ("queued", 1, UNEXPECTED_ERROR)
    assert await runner.run_next(asyncio.Event()) is True
    assert await runner.run_next(asyncio.Event()) is True
    row = await _only_job(session_factory, source["id"])
    assert (row.status, row.attempts) == ("failed", 3)
    assert await runner.run_next(asyncio.Event()) is False


async def test_runner_fails_an_attempt_whose_result_cannot_be_stored(
    authed_client: AsyncClient, session_factory, file_storage, registry, probe
) -> None:
    project_id = await _project(authed_client)
    source = await _attach(authed_client, project_id)

    async def behaviour(ctx: SourceJobContext) -> dict[str, Any]:
        return {"not json": object()}

    probe.behaviour = behaviour
    await _runner(session_factory, file_storage, registry).run_next(asyncio.Event())
    row = await _only_job(session_factory, source["id"])
    assert (row.status, row.attempts) == ("queued", 1)
    assert row.error == UNSTORABLE_RESULT_ERROR


async def test_runner_times_out_a_hanging_handler(
    authed_client: AsyncClient, session_factory, file_storage, registry, probe
) -> None:
    project_id = await _project(authed_client)
    source = await _attach(authed_client, project_id)

    async def behaviour(ctx: SourceJobContext) -> None:
        await asyncio.Event().wait()

    probe.behaviour = behaviour
    runner = _runner(session_factory, file_storage, registry, source_job_timeout_s=0.1)
    assert await asyncio.wait_for(runner.run_next(asyncio.Event()), 5) is True
    row = await _only_job(session_factory, source["id"])
    assert (row.status, row.attempts, row.error) == ("queued", 1, "timed out after 0.1 s")


async def test_runner_hands_the_job_back_on_shutdown_without_using_an_attempt(
    authed_client: AsyncClient, session_factory, file_storage, registry, probe
) -> None:
    project_id = await _project(authed_client)
    source = await _attach(authed_client, project_id)
    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def behaviour(ctx: SourceJobContext) -> None:
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise

    probe.behaviour = behaviour
    stop = asyncio.Event()
    task = asyncio.create_task(_runner(session_factory, file_storage, registry).run_next(stop))
    await asyncio.wait_for(started.wait(), 5)
    stop.set()
    assert await asyncio.wait_for(task, 5) is True

    assert cancelled.is_set()
    row = await _only_job(session_factory, source["id"])
    assert (row.status, row.attempts, row.locked_by) == ("queued", 0, None)


async def test_runner_abandons_the_handler_when_the_lease_is_lost(
    authed_client: AsyncClient, session_factory, file_storage, registry, probe
) -> None:
    project_id = await _project(authed_client)
    source = await _attach(authed_client, project_id)
    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def behaviour(ctx: SourceJobContext) -> None:
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise

    probe.behaviour = behaviour
    # Heartbeat every 0.05 s.
    runner = _runner(session_factory, file_storage, registry, source_job_stale_s=0.2)
    task = asyncio.create_task(runner.run_next(asyncio.Event()))
    await asyncio.wait_for(started.wait(), 5)
    response = await authed_client.delete(f"/api/v1/projects/{project_id}/sources/{source['id']}")
    assert response.status_code == 204
    assert await asyncio.wait_for(task, 5) is True

    assert cancelled.is_set()
    assert (await _only_job(session_factory, source["id"])).status == "cancelled"


async def test_handler_heartbeat_raises_lease_lost_once_cancelled(
    authed_client: AsyncClient, session_factory, file_storage, registry, probe
) -> None:
    project_id = await _project(authed_client)
    source = await _attach(authed_client, project_id)
    started = asyncio.Event()
    proceed = asyncio.Event()
    raised: list[BaseException] = []

    async def behaviour(ctx: SourceJobContext) -> dict[str, Any]:
        started.set()
        await proceed.wait()
        try:
            await ctx.heartbeat()
        except LeaseLost as exc:
            raised.append(exc)
            raise
        return {"unreachable": True}

    probe.behaviour = behaviour
    task = asyncio.create_task(
        _runner(session_factory, file_storage, registry).run_next(asyncio.Event())
    )
    await asyncio.wait_for(started.wait(), 5)
    await _with_queue(session_factory, lambda q: q.cancel_for_source(uuid.UUID(source["id"])))
    proceed.set()
    assert await asyncio.wait_for(task, 5) is True

    assert len(raised) == 1
    row = await _only_job(session_factory, source["id"])
    assert (row.status, row.result) == ("cancelled", None)


async def test_runner_without_kinds_never_touches_the_queue(
    session_factory, file_storage
) -> None:
    runner = _runner(session_factory, file_storage, SourceJobRegistry())
    assert await runner.run_next(asyncio.Event()) is False


async def test_handler_that_ends_cancelled_fails_the_attempt(
    authed_client: AsyncClient, session_factory, file_storage, registry, probe
) -> None:
    project_id = await _project(authed_client)
    source = await _attach(authed_client, project_id)

    async def behaviour(ctx: SourceJobContext) -> None:
        raise asyncio.CancelledError()  # e.g. an inner cancel scope that leaked

    probe.behaviour = behaviour
    runner = _runner(session_factory, file_storage, registry)
    assert await runner.run_next(asyncio.Event()) is True
    row = await _only_job(session_factory, source["id"])
    assert (row.status, row.attempts, row.error) == ("queued", 1, INTERRUPTED_ERROR)


async def test_source_job_error_message_is_stored_and_retried(
    authed_client: AsyncClient, session_factory, file_storage, registry, probe
) -> None:
    project_id = await _project(authed_client)
    source = await _attach(authed_client, project_id)

    async def behaviour(ctx: SourceJobContext) -> None:
        try:
            raise ConnectionError("GET https://api.example.org/?key=secret failed")
        except ConnectionError as exc:
            raise SourceJobError("the catalogue did not answer") from exc

    probe.behaviour = behaviour
    await _runner(session_factory, file_storage, registry).run_next(asyncio.Event())
    row = await _only_job(session_factory, source["id"])
    assert (row.status, row.attempts, row.error) == ("queued", 1, "the catalogue did not answer")


async def test_permanent_source_job_error_fails_without_retries(
    authed_client: AsyncClient, session_factory, file_storage, registry, probe
) -> None:
    project_id = await _project(authed_client)
    source = await _attach(authed_client, project_id)

    async def behaviour(ctx: SourceJobContext) -> None:
        raise PermanentSourceJobError("the file cannot be read")

    probe.behaviour = behaviour
    await _runner(session_factory, file_storage, registry).run_next(asyncio.Event())
    row = await _only_job(session_factory, source["id"])
    assert (row.status, row.attempts, row.max_attempts) == ("failed", 1, 3)
    assert row.error == "the file cannot be read"
    assert row.finished_at is not None


async def test_unexpected_exception_text_is_not_stored(
    authed_client: AsyncClient, session_factory, file_storage, registry, probe, caplog
) -> None:
    project_id = await _project(authed_client)
    source = await _attach(authed_client, project_id)

    async def behaviour(ctx: SourceJobContext) -> None:
        raise ValueError("https://api.example.org/?key=secret returned 500")

    probe.behaviour = behaviour
    await _runner(session_factory, file_storage, registry).run_next(asyncio.Event())
    row = await _only_job(session_factory, source["id"])
    assert row.error == UNEXPECTED_ERROR
    assert "key=secret" in caplog.text  # logged in full, server side only
    body = (await authed_client.get(f"/api/v1/projects/{project_id}/sources/{source['id']}")).json()
    assert "secret" not in str(body)


async def test_run_sync_runs_blocking_work_off_the_event_loop(
    authed_client: AsyncClient, session_factory, file_storage, registry, probe
) -> None:
    project_id = await _project(authed_client)
    source = await _attach(authed_client, project_id)

    async def behaviour(ctx: SourceJobContext) -> dict[str, Any]:
        thread = await ctx.run_sync(lambda base: base + threading.get_ident(), 0)
        return {"other_thread": thread != threading.get_ident()}

    probe.behaviour = behaviour
    await _runner(session_factory, file_storage, registry).run_next(asyncio.Event())
    assert (await _only_job(session_factory, source["id"])).result == {"other_thread": True}


async def test_runner_warns_when_a_handler_blocks_the_event_loop(
    authed_client: AsyncClient, session_factory, file_storage, registry, probe, caplog
) -> None:
    project_id = await _project(authed_client)
    await _attach(authed_client, project_id)

    async def behaviour(ctx: SourceJobContext) -> None:
        await asyncio.sleep(0.01)  # let the heartbeat loop start its first sleep
        time.sleep(1.3)  # noqa: ASYNC251 - the blocking call under test
        await asyncio.sleep(0.2)

    probe.behaviour = behaviour
    runner = _runner(session_factory, file_storage, registry, source_job_stale_s=0.2)
    await runner.run_next(asyncio.Event())
    assert "the event loop was blocked" in caplog.text


async def test_database_error_on_completion_is_left_to_the_stale_sweep(
    authed_client: AsyncClient, session_factory, file_storage, registry, monkeypatch
) -> None:
    project_id = await _project(authed_client)
    source = await _attach(authed_client, project_id)

    async def broken_complete(self, job_id, worker_id, result):
        raise OperationalError("UPDATE source_jobs", {}, Exception("connection lost"))

    monkeypatch.setattr(SqlAlchemySourceJobQueue, "complete", broken_complete)
    with pytest.raises(OperationalError):
        await _runner(session_factory, file_storage, registry).run_next(asyncio.Event())
    row = await _only_job(session_factory, source["id"])
    assert (row.status, row.attempts, row.error) == ("running", 1, None)


async def test_cancelling_the_runner_cancels_the_handler(
    authed_client: AsyncClient, session_factory, file_storage, registry, probe
) -> None:
    project_id = await _project(authed_client)
    await _attach(authed_client, project_id)
    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def behaviour(ctx: SourceJobContext) -> None:
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise

    probe.behaviour = behaviour
    task = asyncio.create_task(
        _runner(session_factory, file_storage, registry).run_next(asyncio.Event())
    )
    await asyncio.wait_for(started.wait(), 5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert cancelled.is_set()


# --------------------------------------------------------------------------
# Housekeeping: unknown kinds, pruning
# --------------------------------------------------------------------------


async def test_old_jobs_of_unregistered_kinds_are_cancelled(
    authed_client: AsyncClient, session_factory
) -> None:
    project_id = await _project(authed_client)
    old = await _only_job(session_factory, (await _attach(authed_client, project_id, "a.pdf"))["id"])
    recent = await _only_job(
        session_factory, (await _attach(authed_client, project_id, "b.pdf"))["id"]
    )
    await _set(session_factory, old.id, created_at=_ago(2 * 86400))

    kept = await _with_queue(session_factory, lambda q: q.cancel_unknown_kinds(["probe"], 86400))
    assert kept == 0
    cancelled = await _with_queue(session_factory, lambda q: q.cancel_unknown_kinds([], 86400))
    assert cancelled == 1
    old_row = await _only_job(session_factory, old.source_id)
    assert (old_row.status, old_row.error) == ("cancelled", "no handler is registered for this kind")
    assert (await _only_job(session_factory, recent.source_id)).status == "queued"


async def test_prune_keeps_the_latest_job_per_kind_and_drops_superseded_ones(
    authed_client: AsyncClient, session_factory
) -> None:
    project_id = await _project(authed_client)
    live = await _attach(authed_client, project_id, "live.pdf")
    gone = await _attach(authed_client, project_id, "gone.pdf")
    first = await _only_job(session_factory, live["id"])
    await _set(
        session_factory, first.id, status="failed", created_at=_ago(90 * 86400), finished_at=_ago(90 * 86400)
    )
    second, _ = await _with_queue(
        session_factory,
        lambda q: q.enqueue(
            project_id=uuid.UUID(project_id),
            source_id=uuid.UUID(live["id"]),
            kind="probe",
            max_attempts=3,
        ),
    )
    await _set(
        session_factory, second.id, status="succeeded", created_at=_ago(60 * 86400), finished_at=_ago(60 * 86400)
    )
    gone_job = await _only_job(session_factory, gone["id"])
    assert (await authed_client.delete(f"/api/v1/projects/{project_id}/sources/{gone['id']}")).status_code == 204
    await _set(session_factory, gone_job.id, finished_at=_ago(60 * 86400))

    pruned = await _with_queue(session_factory, lambda q: q.prune_finished(30 * 86400))
    assert pruned == 2
    assert [row.id for row in await _jobs(session_factory, live["id"])] == [second.id]
    assert await _jobs(session_factory, gone["id"]) == []


# --------------------------------------------------------------------------
# Postgres-only concurrency
# --------------------------------------------------------------------------


@requires_postgres
async def test_concurrent_workers_never_claim_the_same_job(
    authed_client: AsyncClient, session_factory
) -> None:
    project_id = await _project(authed_client)
    for i in range(10):
        await _attach(authed_client, project_id, f"paper-{i}.pdf")

    async def claim_all(worker_id: str) -> list[uuid.UUID]:
        claimed: list[uuid.UUID] = []
        while (job := await _claim(session_factory, worker_id)) is not None:
            claimed.append(job.id)
        return claimed

    results = await asyncio.gather(*(claim_all(f"worker-{n}") for n in range(3)))
    every = [job_id for result in results for job_id in result]
    assert len(every) == 10
    assert len(set(every)) == 10


@requires_postgres
async def test_concurrent_enqueues_of_one_kind_yield_one_active_job(
    authed_client: AsyncClient, session_factory
) -> None:
    project_id = await _project(authed_client)
    source = await _attach(authed_client, project_id)
    existing = await _only_job(session_factory, source["id"])
    await _set(session_factory, existing.id, status="succeeded")

    async def enqueue() -> tuple[SourceJob, bool]:
        return await _with_queue(
            session_factory,
            lambda q: q.enqueue(
                project_id=uuid.UUID(project_id),
                source_id=uuid.UUID(source["id"]),
                kind="probe",
                max_attempts=3,
            ),
        )

    results = await asyncio.gather(*(enqueue() for _ in range(5)))
    assert len({job.id for job, _created in results}) == 1
    assert [created for _job, created in results].count(True) == 1
    statuses = [row.status for row in await _jobs(session_factory, source["id"])]
    assert sorted(statuses) == ["queued", "succeeded"]


@requires_postgres
async def test_enqueue_keeps_working_once_the_statement_is_prepared(
    authed_client: AsyncClient, session_factory
) -> None:
    """Found measuring #240: from its 5th run on one connection psycopg prepares the enqueue,
    Postgres plans it generically, and an `ON CONFLICT ... WHERE status IN ($1, $2)` arbiter can
    no longer be matched to the partial unique index - every later enqueue on that connection
    failed ("no unique or exclusion constraint matching the ON CONFLICT specification"), e.g. a
    project created with 100 sources. The predicate is literal SQL now."""
    project_id = await _project(authed_client)
    sources = [await _attach(authed_client, project_id, f"paper-{i}.pdf") for i in range(12)]
    async with session_factory() as session:
        queue = SqlAlchemySourceJobQueue(session)
        first: dict[str, uuid.UUID] = {}
        for source in sources:
            job, created = await queue.enqueue(
                project_id=uuid.UUID(project_id), source_id=uuid.UUID(source["id"]), kind="other", max_attempts=3
            )
            assert created
            first[source["id"]] = job.id
        for source in sources:  # the conflict path, prepared too: the active job is returned
            job, created = await queue.enqueue(
                project_id=uuid.UUID(project_id), source_id=uuid.UUID(source["id"]), kind="other", max_attempts=3
            )
            assert not created and job.id == first[source["id"]]


@requires_postgres
def test_the_arbiter_predicate_is_the_migrated_index_predicate(monkeypatch: pytest.MonkeyPatch) -> None:
    """`SOURCE_JOB_ACTIVE_SQL` must stay the predicate of `uq_source_jobs_source_kind_active` as
    the migrations create it, or every enqueue fails at runtime."""
    import sqlalchemy as sa
    from alembic import command
    from alembic.config import Config

    from api.infrastructure.db.models import SOURCE_JOB_ACTIVE_SQL

    url = TEST_DATABASE_URL.replace("+asyncpg", "+psycopg")
    monkeypatch.setenv("DATABASE_URL", url)
    get_settings.cache_clear()
    engine = sa.create_engine(url)
    config = Config()
    config.set_main_option("script_location", str(Path(__file__).resolve().parents[2] / "api" / "infrastructure" / "db" / "alembic"))
    try:
        with engine.begin() as conn:
            conn.execute(sa.text("DROP SCHEMA public CASCADE"))
            conn.execute(sa.text("CREATE SCHEMA public"))
        command.upgrade(config, "head")
        predicate = (
            "SELECT pg_get_expr(indpred, indrelid) FROM pg_index "
            "JOIN pg_class ON pg_class.oid = indexrelid WHERE relname = :name"
        )
        with engine.begin() as conn:
            live = conn.execute(sa.text(predicate), {"name": "uq_source_jobs_source_kind_active"}).scalar_one()
            # The constant, normalised by Postgres the same way: a partial index on a copy of the table.
            conn.execute(sa.text("CREATE TABLE arbiter_probe (LIKE source_jobs)"))
            conn.execute(sa.text(f"CREATE INDEX arbiter_probe_ix ON arbiter_probe (source_id) WHERE {SOURCE_JOB_ACTIVE_SQL}"))
            mine = conn.execute(sa.text(predicate), {"name": "arbiter_probe_ix"}).scalar_one()
        assert mine == live
    finally:
        with engine.begin() as conn:
            conn.execute(sa.text("DROP SCHEMA public CASCADE"))
            conn.execute(sa.text("CREATE SCHEMA public"))
        engine.dispose()
        get_settings.cache_clear()
