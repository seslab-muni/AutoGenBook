"""Page counts for sources uploaded before migration 0035: the `locators`
source job and the migration that queues it."""

from __future__ import annotations

import asyncio
import io
import os
import uuid
from pathlib import Path

import pypdfium2 as pdfium
import pytest
import pytest_asyncio
from httpx import AsyncClient
from sqlalchemy import select, update

from tests.api.conftest import add_migration_account
from api.application.locator_job import KIND, LocatorsJob
from api.application.source_jobs import SourceJobRegistry, SourceJobRunner
from api.core.settings import get_settings
from api.infrastructure.db.models import SourceJobRecord, SourceRecord
from api.infrastructure.queue.source_jobs import SqlAlchemySourceJobQueue
from api.presentation.routers.sources import get_source_job_registry

PROJECT = {"title": "Service Science", "subtitle": "S", "authors": ["Ada"], "topic": "services"}
REPO_ROOT = Path(__file__).resolve().parents[2]
_PG_URL = os.getenv("TEST_DATABASE_URL", "sqlite+aiosqlite://")


@pytest_asyncio.fixture
async def session_factory(isolated_session_factory):
    yield isolated_session_factory


@pytest.fixture
def registry() -> SourceJobRegistry:
    return SourceJobRegistry([LocatorsJob()])


@pytest.fixture(autouse=True)
def _register(app, registry: SourceJobRegistry) -> None:
    app.dependency_overrides[get_source_job_registry] = lambda: registry


def _pdf(pages: int) -> bytes:
    pdf = pdfium.PdfDocument.new()
    for _ in range(pages):
        pdf.new_page(612, 792)
    buffer = io.BytesIO()
    pdf.save(buffer)
    return buffer.getvalue()


async def _attach(client: AsyncClient, project_id: str, filename: str, content: bytes) -> dict:
    upload = await client.post("/api/v1/files", files={"file": (filename, content, "application/pdf")})
    assert upload.status_code == 201, upload.text
    response = await client.post(f"/api/v1/projects/{project_id}/sources", json={"fileId": upload.json()["id"]})
    assert response.status_code == 201, response.text
    return response.json()


async def _queue_and_run(client: AsyncClient, session_factory, storage, registry, project_id: str, source_id: str) -> SourceJobRecord:
    async with session_factory() as session:  # as the migration queues it: no endpoint re-queues this kind
        await SqlAlchemySourceJobQueue(session).enqueue(
            project_id=uuid.UUID(project_id), source_id=uuid.UUID(source_id), kind=KIND, max_attempts=3, commit=True
        )
    runner = SourceJobRunner(
        session_factory, storage, get_settings().model_copy(update={"source_job_backoff_base_s": 0}), registry, "worker-1"
    )
    assert await runner.run_next(asyncio.Event()) is True
    async with session_factory() as session:
        return await session.scalar(select(SourceJobRecord).where(SourceJobRecord.source_id == uuid.UUID(source_id)))


async def test_the_job_counts_pages_and_leaves_the_record_alone(
    authed_client: AsyncClient, session_factory, file_storage, registry
) -> None:
    project_id = (await authed_client.post("/api/v1/projects", json=PROJECT)).json()["id"]
    source = await _attach(authed_client, project_id, "three.pdf", _pdf(3))
    assert source["jobs"] == [] and source["locatorCount"] is None  # an upload queues no such job
    refused = await authed_client.post(f"/api/v1/projects/{project_id}/sources/{source['id']}/jobs", json={"kind": KIND})
    assert refused.status_code == 422
    record = {"id": "x", "type": "book", "title": "Kept"}
    async with session_factory() as session:
        await session.execute(
            update(SourceRecord).where(SourceRecord.id == uuid.UUID(source["id"]))
            .values(bib_record=record, bib_status="suggested", bib_source="llm")
        )
        await session.commit()

    job = await _queue_and_run(authed_client, session_factory, file_storage, registry, project_id, source["id"])
    assert (job.status, job.result) == ("succeeded", {"unit": "page", "count": 3})
    after = (await authed_client.get(f"/api/v1/projects/{project_id}/sources/{source['id']}")).json()
    assert after["locatorCount"] == 3
    assert (after["bibStatus"], after["bibRecord"], after["bibSource"]) == ("suggested", record, "llm")


async def test_the_job_counts_the_slides_of_a_pptx(
    authed_client: AsyncClient, session_factory, file_storage, registry
) -> None:
    from pptx import Presentation

    deck = Presentation()
    for _ in range(4):
        deck.slides.add_slide(deck.slide_layouts[6])
    buffer = io.BytesIO()
    deck.save(buffer)
    project_id = (await authed_client.post("/api/v1/projects", json=PROJECT)).json()["id"]
    source = await _attach(authed_client, project_id, "deck.pptx", buffer.getvalue())
    job = await _queue_and_run(authed_client, session_factory, file_storage, registry, project_id, source["id"])
    assert (job.status, job.result) == ("succeeded", {"unit": "slide", "count": 4})
    assert (await authed_client.get(f"/api/v1/projects/{project_id}/sources/{source['id']}")).json()["locatorCount"] == 4


async def test_a_file_missing_from_storage_fails_the_job_at_once(
    authed_client: AsyncClient, session_factory, file_storage, registry
) -> None:
    project_id = (await authed_client.post("/api/v1/projects", json=PROJECT)).json()["id"]
    source = await _attach(authed_client, project_id, "lost.pdf", _pdf(2))
    file_storage._objects.clear()
    job = await _queue_and_run(authed_client, session_factory, file_storage, registry, project_id, source["id"])
    assert (job.status, job.attempts, job.error) == ("failed", 1, "the file is missing from storage")


async def test_a_counted_source_is_not_read_again(
    authed_client: AsyncClient, session_factory, file_storage, registry
) -> None:
    project_id = (await authed_client.post("/api/v1/projects", json=PROJECT)).json()["id"]
    source = await _attach(authed_client, project_id, "two.pdf", _pdf(2))
    async with session_factory() as session:
        await session.execute(update(SourceRecord).where(SourceRecord.id == uuid.UUID(source["id"])).values(locator_count=9))
        await session.commit()
    job = await _queue_and_run(authed_client, session_factory, file_storage, registry, project_id, source["id"])
    assert (job.status, job.result) == ("succeeded", {"skipped": "counted"})
    assert (await authed_client.get(f"/api/v1/projects/{project_id}/sources/{source['id']}")).json()["locatorCount"] == 9


async def test_an_unreadable_file_fails_the_job_and_stays_unknown(
    authed_client: AsyncClient, session_factory, file_storage, registry
) -> None:
    project_id = (await authed_client.post("/api/v1/projects", json=PROJECT)).json()["id"]
    source = await _attach(authed_client, project_id, "broken.pdf", b"%PDF-1.7 not really")
    job = await _queue_and_run(authed_client, session_factory, file_storage, registry, project_id, source["id"])
    assert (job.status, job.attempts, job.error) == ("failed", 1, "the file could not be read")
    assert (await authed_client.get(f"/api/v1/projects/{project_id}/sources/{source['id']}")).json()["locatorCount"] is None


@pytest.mark.skipif(not _PG_URL.startswith("postgresql"), reason="the migrations run on Postgres only")
def test_migration_0038_counts_unpaged_sources_and_queues_the_paged_ones(monkeypatch: pytest.MonkeyPatch) -> None:
    """Live uncounted sources of live projects: a format without pages gets 0, a PDF/PPTX one queued
    `locators` job (due after the rollout); counted, removed and other-project sources are untouched;
    a second upgrade queues nothing; the downgrade removes only the unstarted backfill jobs."""
    import sqlalchemy as sa
    from alembic import command
    from alembic.config import Config

    url = _PG_URL.replace("+asyncpg", "+psycopg")
    monkeypatch.setenv("DATABASE_URL", url)
    get_settings.cache_clear()
    engine = sa.create_engine(url)
    config = Config()
    config.set_main_option("script_location", str(REPO_ROOT / "api" / "infrastructure" / "db" / "alembic"))

    def reset() -> None:
        with engine.begin() as conn:
            conn.execute(sa.text("DROP SCHEMA public CASCADE"))
            conn.execute(sa.text("CREATE SCHEMA public"))

    reset()
    try:
        command.upgrade(config, "0036_backfill_figures_jobs")
        add_migration_account(engine)
        project, gone = uuid.uuid4(), uuid.uuid4()
        # name: (count, source removed, project removed)
        rows = {
            "a.pdf": (None, False, False), "deck.PPTX": (None, False, False), "notes.md": (None, False, False),
            "paper.docx": (None, False, False), "pic.png": (None, False, False), "done.pdf": (7, False, False),
            "removed.pdf": (None, True, False), "gone.pdf": (None, False, True), "gone.md": (None, False, True),
        }
        ids = {name: uuid.uuid4() for name in rows}
        with engine.begin() as conn:
            for pid, deleted in ((project, "NULL"), (gone, "now()")):
                conn.execute(sa.text(
                    "INSERT INTO projects (id, title, subtitle, authors, topic, target_audience, total_pages_budget, "
                    "equation_frequency_level, do_consider_outline, do_consider_previous_sections, output_format, "
                    f"max_outline_levels, llm_model, deleted_at) VALUES (:id, 't', 's', '[]', 'x', 'graduate', 10, 1, "
                    f"true, true, 'markdown', 3, 'm', {deleted})"
                ), {"id": pid})
            for name, (count, removed, in_gone) in rows.items():
                fid = uuid.uuid4()
                conn.execute(sa.text(
                    "INSERT INTO files (id, storage_key, filename, content_type, size_bytes, sha256, kind, kb_eligible, created_at) "
                    "VALUES (:id, :key, :name, 'application/pdf', 1, :sha, 'upload', true, now())"
                ), {"id": fid, "key": f"k/{name}", "name": name, "sha": "0" * 64})
                conn.execute(sa.text(
                    "INSERT INTO project_sources (id, project_id, file_id, source_type, status, created_at, deleted_at, locator_count) "
                    f"VALUES (:id, :pid, :fid, 'pdf', 'ready', now(), {'now()' if removed else 'NULL'}, :count)"
                ), {"id": ids[name], "pid": gone if in_gone else project, "fid": fid, "count": count})

        def counts() -> dict[str, int | None]:
            with engine.connect() as conn:
                return {
                    name: conn.execute(sa.text("SELECT locator_count FROM project_sources WHERE id = :id"), {"id": sid}).scalar_one()
                    for name, sid in ids.items()
                }

        def queued() -> set[uuid.UUID]:
            with engine.connect() as conn:
                return set(conn.execute(sa.text("SELECT source_id FROM source_jobs WHERE kind = 'locators' AND status = 'queued'")).scalars())

        command.upgrade(config, "0038_backfill_locator_counts")
        assert counts() == {
            "a.pdf": None, "deck.PPTX": None, "notes.md": 0, "paper.docx": 0, "pic.png": None, "done.pdf": 7,
            "removed.pdf": None, "gone.pdf": None, "gone.md": None,
        }
        assert queued() == {ids["a.pdf"], ids["deck.PPTX"]}
        with engine.connect() as conn:
            now = conn.execute(sa.text("SELECT now()")).scalar_one()
            due = sorted(conn.execute(sa.text("SELECT available_at FROM source_jobs WHERE kind = 'locators'")).scalars())
        assert (due[0] - now).total_seconds() > 19 * 60  # not before the previous workers are gone

        command.downgrade(config, "0037_project_extended_reviews")
        assert queued() == set()
        command.upgrade(config, "head")
        command.upgrade(config, "head")
        assert queued() == {ids["a.pdf"], ids["deck.PPTX"]}
    finally:
        reset()
        engine.dispose()
        get_settings.cache_clear()
