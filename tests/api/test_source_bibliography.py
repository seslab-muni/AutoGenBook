"""Bibliographic records of sources (issue #175): the `bibliography` source
job (resolver faked), the record endpoints, the migration's backfill and the
worker's sidecar staging."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
import uuid
from datetime import datetime, timedelta, timezone
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import httpx
import pytest
import pytest_asyncio
from httpx import AsyncClient
from sqlalchemy import select, update

from tests.api.conftest import add_migration_account
from api.application.bibliography import KIND, BibliographyJob, legacy_fields
from api.application.runs import _stage_bib_record
from api.application.source_jobs import SourceJobRegistry, SourceJobRunner
from api.core.settings import Settings, get_settings
from api.domain.models import BibStatus
from api.infrastructure.db.models import SourceJobRecord, SourceRecord
from api.infrastructure.storage.memory import InMemoryFileStorage
from api.presentation.routers.sources import get_bib_resolver, get_source_job_registry
from engine.bibliography import Resolver, ResolveResult, UnreadableDocument
from engine.bibliography.http import BibHttp
from engine.bibliography.sidecar import SIDECAR_NAME, read_sidecar
from engine.config import BibSettings

TEST_DATABASE_URL = os.getenv("TEST_DATABASE_URL", "sqlite+aiosqlite://")
requires_postgres = pytest.mark.skipif(
    not TEST_DATABASE_URL.startswith("postgresql"), reason="the migrations run on Postgres only"
)

PROJECT = {"title": "Service Science", "subtitle": "S", "authors": ["Ada"], "topic": "services"}
PDF_BYTES = b"%PDF-1.7 a test document"
RECORD = {
    "type": "article-journal",
    "title": "Fundamentals of Service Science",
    "author": [{"family": "Maglio", "given": "Paul P."}, {"family": "Spohrer", "given": "Jim"}],
    "issued": {"date-parts": [[2008]]},
    "container-title": "Journal of the Academy of Marketing Science",
    "DOI": "10.1007/s11747-007-0058-9",
}


class FakeResolver:
    """Stands in for `engine.bibliography.Resolver`: `outcome(path, id)`
    returns the `ResolveResult` (or raises)."""

    def __init__(self, outcome: Callable[[Path, str], ResolveResult]) -> None:
        self.outcome = outcome
        self.calls: list[tuple[str, str, bool]] = []
        self.llm_given: list[bool] = []
        self.scans: list[Any] = []

    def factory(self, settings: BibSettings, llm: Any) -> "FakeResolver":
        self.llm_given.append(llm is not None)
        return self

    async def __aenter__(self) -> "FakeResolver":
        return self

    async def __aexit__(self, *_exc: object) -> None:
        return None

    async def resolve_file(self, path: Path, *, id: str, scans: Any = None) -> ResolveResult:
        self.calls.append((path.name, id, path.is_file()))
        self.scans.append(scans)
        return self.outcome(path, id)


def _found(status: str = "verified", source: str = "doi") -> Callable[[Path, str], ResolveResult]:
    return lambda _path, id: ResolveResult({**RECORD, "id": id}, status, source)  # type: ignore[arg-type]


@pytest_asyncio.fixture
async def session_factory(isolated_session_factory):
    yield isolated_session_factory


@pytest.fixture
def resolver() -> FakeResolver:
    return FakeResolver(_found())


@pytest.fixture
def registry(resolver: FakeResolver) -> SourceJobRegistry:
    # No LLM endpoint in the environment: the LLM step is skipped.
    return SourceJobRegistry([BibliographyJob(resolver_factory=resolver.factory, env={})])


@pytest.fixture(autouse=True)
def _register(app, registry: SourceJobRegistry) -> None:
    app.dependency_overrides[get_source_job_registry] = lambda: registry


def _settings(**overrides: Any) -> Settings:
    return get_settings().model_copy(update={"source_job_backoff_base_s": 0, **overrides})


def _runner(session_factory, storage: InMemoryFileStorage, registry: SourceJobRegistry) -> SourceJobRunner:
    return SourceJobRunner(session_factory, storage, _settings(), registry, "worker-1")


async def _project(client: AsyncClient) -> str:
    response = await client.post("/api/v1/projects", json=PROJECT)
    assert response.status_code == 201, response.text
    return response.json()["id"]


async def _attach(
    client: AsyncClient, project_id: str, filename: str = "maglio.pdf", content: bytes = PDF_BYTES
) -> dict:
    upload = await client.post("/api/v1/files", files={"file": (filename, content, "application/pdf")})
    assert upload.status_code == 201, upload.text
    response = await client.post(f"/api/v1/projects/{project_id}/sources", json={"fileId": upload.json()["id"]})
    assert response.status_code == 201, response.text
    return response.json()


async def _source(client: AsyncClient, project_id: str, source_id: str) -> dict:
    response = await client.get(f"/api/v1/projects/{project_id}/sources/{source_id}")
    assert response.status_code == 200, response.text
    return response.json()


async def _make_due(session_factory, job_id: uuid.UUID) -> None:
    """Skip a retry's backoff."""
    async with session_factory() as session:
        await session.execute(
            update(SourceJobRecord).where(SourceJobRecord.id == job_id)
            .values(available_at=datetime.now(timezone.utc) - timedelta(seconds=1))
        )
        await session.commit()


async def _job(session_factory, source_id: str) -> SourceJobRecord:
    async with session_factory() as session:
        rows = list(
            await session.scalars(
                select(SourceJobRecord)
                .where(SourceJobRecord.source_id == uuid.UUID(source_id), SourceJobRecord.kind == KIND)
                .order_by(SourceJobRecord.created_at.desc())
            )
        )
    return rows[0]


async def _set_bib(session_factory, source_id: str, **values: Any) -> None:
    async with session_factory() as session:
        await session.execute(update(SourceRecord).where(SourceRecord.id == uuid.UUID(source_id)).values(**values))
        await session.commit()


# ------------------------------------------------------------------- job


async def test_upload_queues_a_job_that_stores_a_verified_record(
    authed_client: AsyncClient, session_factory, file_storage, registry, resolver
) -> None:
    project_id = await _project(authed_client)
    source = await _attach(authed_client, project_id)
    assert (source["bibStatus"], source["bibRecord"], source["bibSource"], source["bibResolvedAt"]) == (
        "missing", None, None, None,
    )
    assert [job["kind"] for job in source["jobs"]] == [KIND]

    assert await _runner(session_factory, file_storage, registry).run_next(asyncio.Event()) is True

    assert resolver.calls == [("maglio.pdf", source["kbSourceId"], True)]
    assert resolver.llm_given == [False]
    stored = await _source(authed_client, project_id, source["id"])
    assert (stored["bibStatus"], stored["bibSource"]) == ("verified", "doi")
    assert stored["bibResolvedAt"] is not None
    assert stored["bibRecord"] == {**RECORD, "id": source["kbSourceId"]}
    # The legacy free-text fields mirror the record.
    assert stored["authors"] == "Maglio, Paul P.; Spohrer, Jim"
    assert (stored["year"], stored["doi"]) == ("2008", "10.1007/s11747-007-0058-9")
    job = await _job(session_factory, source["id"])
    assert (job.status, job.result["status"], job.result["stored"]) == ("succeeded", "verified", True)
    assert stored["jobs"][0]["status"] == "succeeded"


async def test_a_markdown_source_gets_a_job_too(authed_client: AsyncClient) -> None:
    project_id = await _project(authed_client)
    notes = await _attach(authed_client, project_id, "notes.md")
    assert [job["kind"] for job in notes["jobs"]] == [KIND]


async def test_a_job_never_overwrites_a_manual_record(
    authed_client: AsyncClient, session_factory, file_storage, registry, resolver
) -> None:
    project_id = await _project(authed_client)
    source = await _attach(authed_client, project_id)
    mine = {"type": "book", "title": "My own record"}
    patched = await authed_client.patch(
        f"/api/v1/projects/{project_id}/sources/{source['id']}", json={"bibRecord": mine}
    )
    assert patched.status_code == 200, patched.text
    assert await _runner(session_factory, file_storage, registry).run_next(asyncio.Event()) is True
    assert resolver.calls == []  # skipped without resolving
    stored = await _source(authed_client, project_id, source["id"])
    assert (stored["bibStatus"], stored["bibSource"], stored["bibRecord"]["title"]) == ("manual", "user", "My own record")
    assert (await _job(session_factory, source["id"])).result == {"skipped": "manual"}


async def test_a_manual_record_still_gets_its_page_count(
    authed_client: AsyncClient, session_factory, file_storage, registry, resolver
) -> None:
    """Issue #375: a file attached to an imported entry arrives with a `manual` record; its job
    resolves nothing but counts the pages the citation picker checks against."""
    project_id = await _project(authed_client)
    notes = await _attach(authed_client, project_id, "notes.md", b"# Notes\n\nText.")
    await authed_client.patch(
        f"/api/v1/projects/{project_id}/sources/{notes['id']}", json={"bibRecord": {"type": "book", "title": "Mine"}}
    )
    assert await _runner(session_factory, file_storage, registry).run_next(asyncio.Event()) is True
    assert resolver.calls == []
    stored = await _source(authed_client, project_id, notes["id"])
    assert (stored["bibStatus"], stored["locatorCount"]) == ("manual", 0)


async def test_a_record_made_manual_while_the_job_runs_is_kept(
    authed_client: AsyncClient, session_factory, file_storage, registry, resolver
) -> None:
    project_id = await _project(authed_client)
    source = await _attach(authed_client, project_id)

    async def resolve_file(path: Path, *, id: str, scans: Any = None) -> ResolveResult:
        await _set_bib(
            session_factory, source["id"], bib_status="manual", bib_source="user",
            bib_record={"id": id, "type": "book", "title": "Typed by hand"},
        )
        return ResolveResult({**RECORD, "id": id}, "verified", "doi")

    resolver.resolve_file = resolve_file  # type: ignore[method-assign]
    assert await _runner(session_factory, file_storage, registry).run_next(asyncio.Event()) is True
    stored = await _source(authed_client, project_id, source["id"])
    assert (stored["bibStatus"], stored["bibRecord"]["title"]) == ("manual", "Typed by hand")
    assert (await _job(session_factory, source["id"])).result["stored"] is False


async def test_re_resolving_replaces_a_suggestion_but_never_with_nothing(
    authed_client: AsyncClient, session_factory, file_storage, registry, resolver
) -> None:
    project_id = await _project(authed_client)
    source = await _attach(authed_client, project_id)
    runner = _runner(session_factory, file_storage, registry)
    resolver.outcome = _found("suggested", "crossref-search")
    assert await runner.run_next(asyncio.Event()) is True
    assert (await _source(authed_client, project_id, source["id"]))["bibStatus"] == "suggested"

    url = f"/api/v1/projects/{project_id}/sources/{source['id']}/jobs"
    resolver.outcome = lambda _p, _id: ResolveResult(None, "missing")
    assert (await authed_client.post(url, json={"kind": KIND})).status_code == 202
    assert await runner.run_next(asyncio.Event()) is True
    kept = await _source(authed_client, project_id, source["id"])
    assert (kept["bibStatus"], kept["bibSource"], kept["bibRecord"]["title"]) == (
        "suggested", "crossref-search", RECORD["title"],
    )

    resolver.outcome = _found("verified", "doi")
    assert (await authed_client.post(url, json={"kind": KIND})).status_code == 202
    assert await runner.run_next(asyncio.Event()) is True
    assert (await _source(authed_client, project_id, source["id"]))["bibStatus"] == "verified"


async def test_the_job_records_how_many_pages_the_file_has(
    authed_client: AsyncClient, session_factory, file_storage, registry, resolver
) -> None:
    """Close-out item 5: the `[@` picker checks a page number against `locatorCount`."""
    import io

    import pypdfium2 as pdfium

    pdf = pdfium.PdfDocument.new()
    for _ in range(3):
        pdf.new_page(612, 792)
    buffer = io.BytesIO()
    pdf.save(buffer)
    project_id = await _project(authed_client)
    source = await _attach(authed_client, project_id, "three.pdf", buffer.getvalue())
    assert source["locatorCount"] is None
    resolver.outcome = lambda _p, _id: ResolveResult(None, "missing")
    assert await _runner(session_factory, file_storage, registry).run_next(asyncio.Event()) is True
    assert (await _source(authed_client, project_id, source["id"]))["locatorCount"] == 3

    # A format without pages records 0 (the picker takes no page); an unreadable PDF stays unknown.
    notes = await _attach(authed_client, project_id, "notes.md", b"# Notes\n\nText.")
    broken = await _attach(authed_client, project_id, "broken.pdf", b"%PDF-1.7 not really")
    runner = _runner(session_factory, file_storage, registry)
    while await runner.run_next(asyncio.Event()):
        pass
    assert (await _source(authed_client, project_id, notes["id"]))["locatorCount"] == 0
    assert (await _source(authed_client, project_id, broken["id"]))["locatorCount"] is None


async def test_nothing_found_stores_missing_with_a_resolution_time(
    authed_client: AsyncClient, session_factory, file_storage, registry, resolver
) -> None:
    project_id = await _project(authed_client)
    source = await _attach(authed_client, project_id)
    resolver.outcome = lambda _p, _id: ResolveResult(None, "missing")
    assert await _runner(session_factory, file_storage, registry).run_next(asyncio.Event()) is True
    stored = await _source(authed_client, project_id, source["id"])
    assert (stored["bibStatus"], stored["bibRecord"]) == ("missing", None)
    assert stored["bibResolvedAt"] is not None
    assert (await _job(session_factory, source["id"])).status == "succeeded"


async def test_failed_lookups_without_a_record_are_retried(
    authed_client: AsyncClient, session_factory, file_storage, registry, resolver
) -> None:
    project_id = await _project(authed_client)
    source = await _attach(authed_client, project_id)
    resolver.outcome = lambda _p, _id: ResolveResult(None, "missing", lookup_errors=["doi 10.1/x: HTTP 503 from doi.org"])
    assert await _runner(session_factory, file_storage, registry).run_next(asyncio.Event()) is True
    job = await _job(session_factory, source["id"])
    assert (job.status, job.attempts, job.error) == ("queued", 1, "bibliographic services did not answer")
    assert "doi.org" not in (job.error or "")
    assert (await _source(authed_client, project_id, source["id"]))["bibResolvedAt"] is None


async def test_services_that_never_answer_leave_the_source_missing_with_the_reason(
    authed_client: AsyncClient, session_factory, file_storage, registry, resolver
) -> None:
    """The case seen end to end: a slide deck with no identifier while the title-search service
    answers 429 (keyless OpenAlex out of budget). Retried with backoff within the attempt cap,
    then the source is `missing` (needs a record) with the reason on the job - never `failed`."""
    project_id = await _project(authed_client)
    source = await _attach(authed_client, project_id, filename="workshop.pptx")
    resolver.outcome = lambda _p, _id: ResolveResult(
        None, "missing", lookup_errors=["openalex-search: HTTP 429 from api.openalex.org"]
    )
    runner = _runner(session_factory, file_storage, registry)
    job = await _job(session_factory, source["id"])
    for attempt in range(1, job.max_attempts + 1):
        await _make_due(session_factory, job.id)
        assert await runner.run_next(asyncio.Event()) is True
        job = await _job(session_factory, source["id"])
        if attempt < job.max_attempts:
            assert (job.status, job.attempts) == ("queued", attempt)
    assert (job.status, job.attempts) == ("succeeded", job.max_attempts)
    listed = await _source(authed_client, project_id, source["id"])
    assert listed["bibStatus"] == "missing"
    [bib_job] = [j for j in listed["jobs"] if j["kind"] == "bibliography"]
    assert (bib_job["status"], bib_job["note"]) == ("succeeded", "bibliographic services did not answer")
    assert bib_job["reason"] == "lookups_unanswered"


@pytest.mark.parametrize(
    "reading,reason",
    [("scan", "scan"), ("ocr-failed", "ocr_failed"), ("ocr-language", "ocr_language")],
)
async def test_a_scan_with_no_text_to_look_up_says_why(
    authed_client: AsyncClient, session_factory, file_storage, registry, resolver, reading: str, reason: str
) -> None:
    """Issue #401: a scan that gave nothing to look up ends `missing` with the reason on the job."""
    project_id = await _project(authed_client)
    source = await _attach(authed_client, project_id)
    resolver.outcome = lambda _p, _id: ResolveResult(None, "missing", reading=reading)  # type: ignore[arg-type]
    runner = _runner(session_factory, file_storage, registry)
    job = await _job(session_factory, source["id"])
    # A failed OCR may pass: retried while attempts remain, the reason kept on the last one.
    for attempt in range(1, (job.max_attempts if reading == "ocr-failed" else 1) + 1):
        await _make_due(session_factory, job.id)
        assert await runner.run_next(asyncio.Event()) is True
        job = await _job(session_factory, source["id"])
        if reading == "ocr-failed" and attempt < job.max_attempts:
            assert (job.status, job.error) == ("queued", "OCR failed on a page of the scan")
    listed = await _source(authed_client, project_id, source["id"])
    [bib_job] = [j for j in listed["jobs"] if j["kind"] == "bibliography"]
    assert (listed["bibStatus"], bib_job["status"], bib_job["reason"]) == ("missing", "succeeded", reason)
    assert bib_job["note"]


async def test_a_scan_read_well_enough_for_a_record_carries_no_reason(
    authed_client: AsyncClient, session_factory, file_storage, registry, resolver
) -> None:
    project_id = await _project(authed_client)
    source = await _attach(authed_client, project_id)
    resolver.outcome = lambda _p, id: ResolveResult({**RECORD, "id": id}, "verified", "doi", reading="ocr-language")
    assert await _runner(session_factory, file_storage, registry).run_next(asyncio.Event()) is True
    [bib_job] = [j for j in (await _source(authed_client, project_id, source["id"]))["jobs"] if j["kind"] == KIND]
    assert (bib_job["reason"], bib_job["note"]) == (None, None)


@pytest.mark.parametrize("ocr", [True, False])
async def test_scans_are_ocrd_as_a_runs_kb_build_reads_them(
    authed_client: AsyncClient, session_factory, file_storage, monkeypatch, ocr: bool
) -> None:
    """The KB's options (`AUTOGENBOOK_KB_OCR*`, the project's language) and its cache, so the pages
    the lookup OCRs are not read again by a run (issue #401); nothing with OCR off."""
    from engine.retrieval import extract

    monkeypatch.setattr(extract, "installed_ocr_languages", lambda: {"eng", "ces"})
    resolver = FakeResolver(_found())
    env = {"AUTOGENBOOK_KB_OCR": "1" if ocr else "0", "AUTOGENBOOK_KB_OCR_LANG": "auto"}
    registry = SourceJobRegistry([BibliographyJob(resolver_factory=resolver.factory, env=env)])
    response = await authed_client.post("/api/v1/projects", json={**PROJECT, "language": "cs"})
    assert response.status_code == 201, response.text
    await _attach(authed_client, response.json()["id"])
    assert await _runner(session_factory, file_storage, registry).run_next(asyncio.Event()) is True
    [scans] = resolver.scans
    if not ocr:
        assert scans is None
        return
    assert (scans.options.ocr, scans.options.ocr_lang, scans.options.ocr_note) == (True, "ces+eng", None)
    assert scans.options.cache_dir == Path(_settings().kb_extract_cache_dir)


async def test_an_unreadable_file_fails_the_job_at_once(
    authed_client: AsyncClient, session_factory, file_storage, registry, resolver
) -> None:
    project_id = await _project(authed_client)
    source = await _attach(authed_client, project_id)

    def unreadable(path: Path, _id: str) -> ResolveResult:
        raise UnreadableDocument(f"{path.name} could not be read")

    resolver.outcome = unreadable
    assert await _runner(session_factory, file_storage, registry).run_next(asyncio.Event()) is True
    job = await _job(session_factory, source["id"])
    assert (job.status, job.attempts, job.error) == ("failed", 1, "the file could not be read")


async def test_the_llm_step_uses_the_deployment_endpoint_when_configured(
    authed_client: AsyncClient, session_factory, file_storage
) -> None:
    resolver = FakeResolver(_found())
    env = {"AUTOGENBOOK_LLM_BASE_URL": "http://llm.local/v1", "AUTOGENBOOK_LLM_API_KEY": "k"}
    registry = SourceJobRegistry([BibliographyJob(resolver_factory=resolver.factory, env=env)])
    project_id = await _project(authed_client)
    await _attach(authed_client, project_id)
    assert await _runner(session_factory, file_storage, registry).run_next(asyncio.Event()) is True
    assert resolver.llm_given == [True]


async def test_the_projects_model_reads_the_record_in_place_of_a_retired_mini_model(
    authed_client: AsyncClient, session_factory, file_storage, caplog
) -> None:
    """Issue #433: the deployment's mini model first, the project's model when the endpoint
    does not offer it - and the log names the deployment setting to fix."""
    resolver = FakeResolver(_found())
    seen: list[tuple[str, str]] = []

    def factory(settings: BibSettings, llm: Any) -> FakeResolver:
        seen.append((llm.settings.model, llm.settings.mini_model))
        llm._unavailable["retired-mini"] = time.monotonic()  # what a refused request records
        return resolver

    env = {
        "AUTOGENBOOK_LLM_BASE_URL": "http://llm.local/v1", "AUTOGENBOOK_LLM_API_KEY": "k",
        "AUTOGENBOOK_LLM_MODEL": "deployment-main", "AUTOGENBOOK_LLM_MINI_MODEL": "retired-mini",
    }
    registry = SourceJobRegistry([BibliographyJob(resolver_factory=factory, env=env)])
    response = await authed_client.post("/api/v1/projects", json={**PROJECT, "llmModel": "project-model"})
    assert response.status_code == 201, response.text
    await _attach(authed_client, response.json()["id"])
    caplog.set_level(logging.WARNING, logger="api.application.bibliography")
    assert await _runner(session_factory, file_storage, registry).run_next(asyncio.Event()) is True
    assert seen == [("project-model", "retired-mini")]
    assert any(
        "AUTOGENBOOK_LLM_MINI_MODEL" in r.getMessage() and "project-model" in r.getMessage() for r in caplog.records
    )


def test_legacy_fields_leave_out_what_the_record_lacks() -> None:
    assert legacy_fields({"type": "book", "title": "T", "author": [{"literal": "WHO"}]}) == {"authors": "WHO"}
    assert legacy_fields({"type": "book", "title": "T"}) == {}


# ------------------------------------------------------------- endpoints


async def test_patch_stores_a_manual_record_with_the_kb_source_id(authed_client: AsyncClient) -> None:
    project_id = await _project(authed_client)
    source = await _attach(authed_client, project_id)
    url = f"/api/v1/projects/{project_id}/sources/{source['id']}"
    sent = {**RECORD, "id": "spoofed", "title": "  Fundamentals of <i>Service</i> Science ", "authors": "x", "note": "kept? no"}
    response = await authed_client.patch(url, json={"bibRecord": sent, "authors": "ignored", "description": "d"})
    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["bibStatus"], body["bibSource"]) == ("manual", "user")
    assert body["bibRecord"]["id"] == source["kbSourceId"]
    assert body["bibRecord"]["title"] == "Fundamentals of Service Science"
    assert "authors" not in body["bibRecord"] and "note" not in body["bibRecord"]
    assert (body["authors"], body["description"]) == ("Maglio, Paul P.; Spohrer, Jim", "d")

    cleared = await authed_client.patch(url, json={"bibRecord": None})
    assert cleared.status_code == 200, cleared.text
    body = cleared.json()
    assert (body["bibStatus"], body["bibSource"], body["bibRecord"], body["bibResolvedAt"]) == (
        "missing", None, None, None,
    )
    assert body["authors"] == "Maglio, Paul P.; Spohrer, Jim"  # legacy fields stay


async def test_patch_without_a_record_leaves_the_record_alone(
    authed_client: AsyncClient, session_factory
) -> None:
    project_id = await _project(authed_client)
    source = await _attach(authed_client, project_id)
    await _set_bib(session_factory, source["id"], bib_status="verified", bib_source="doi", bib_record={**RECORD, "id": "x"})
    response = await authed_client.patch(
        f"/api/v1/projects/{project_id}/sources/{source['id']}", json={"description": "notes"}
    )
    assert response.status_code == 200, response.text
    assert (response.json()["bibStatus"], response.json()["bibRecord"]["title"]) == ("verified", RECORD["title"])


@pytest.mark.parametrize(
    "record",
    [
        {"type": "article-journal"},  # no title
        {"type": "article-journal", "title": ""},
        {"type": "not-a-csl-type", "title": "T"},
        {"type": "book", "title": "T", "author": [{"given": "Only"}]},
        {"type": "book", "title": "T", "issued": {"date-parts": [["two thousand"]]}},
        {"type": "book", "title": "T", "note": "x" * 17000},
        {"type": "book", "title": "T", "publisher": "x" * 2001},
        {"type": "book", "title": "T", "author": [{"family": f"N{i}"} for i in range(201)]},
        {"type": "book", "title": "<b></b>"},  # nothing left once markup is stripped
    ],
)
async def test_patch_rejects_an_invalid_record(authed_client: AsyncClient, record: dict) -> None:
    project_id = await _project(authed_client)
    source = await _attach(authed_client, project_id)
    response = await authed_client.patch(
        f"/api/v1/projects/{project_id}/sources/{source['id']}", json={"bibRecord": record}
    )
    assert response.status_code == 422, response.text
    assert (await _source(authed_client, project_id, source["id"]))["bibStatus"] == "missing"


async def test_confirm_turns_the_suggestion_the_user_saw_into_their_record(
    authed_client: AsyncClient, session_factory, file_storage, registry, resolver
) -> None:
    project_id = await _project(authed_client)
    source = await _attach(authed_client, project_id)
    url = f"/api/v1/projects/{project_id}/sources/{source['id']}/bibliography/confirm"
    runner = _runner(session_factory, file_storage, registry)
    missing = await authed_client.post(url, json={"bibResolvedAt": "2026-01-01T00:00:00Z"})
    assert missing.status_code == 409 and missing.json()["code"] == "bib_not_suggested"

    resolver.outcome = _found("suggested", "crossref-search")
    assert await runner.run_next(asyncio.Event()) is True
    seen = await _source(authed_client, project_id, source["id"])
    assert (await authed_client.post(url, json={})).status_code == 422

    # Re-resolved between the user's read and their confirm: a different
    # suggestion now, which they never saw.
    resolver.outcome = lambda _p, id: ResolveResult({**RECORD, "id": id, "title": "Another work"}, "suggested", "llm")
    jobs = f"/api/v1/projects/{project_id}/sources/{source['id']}/jobs"
    assert (await authed_client.post(jobs, json={"kind": KIND})).status_code == 202
    assert await runner.run_next(asyncio.Event()) is True
    stale = await authed_client.post(url, json={"bibResolvedAt": seen["bibResolvedAt"]})
    assert stale.status_code == 409 and stale.json()["code"] == "bib_changed"

    current = await _source(authed_client, project_id, source["id"])
    confirmed = await authed_client.post(url, json={"bibResolvedAt": current["bibResolvedAt"]})
    assert confirmed.status_code == 200, confirmed.text
    body = confirmed.json()
    assert (body["bibStatus"], body["bibSource"], body["bibRecord"]["title"]) == ("manual", "llm", "Another work")
    again = await authed_client.post(url, json={"bibResolvedAt": current["bibResolvedAt"]})
    assert again.status_code == 409 and again.json()["code"] == "bib_not_suggested"
    assert (await authed_client.post(
        f"/api/v1/projects/{project_id}/sources/{uuid.uuid4()}/bibliography/confirm",
        json={"bibResolvedAt": current["bibResolvedAt"]},
    )).status_code == 404


async def test_a_job_fills_only_empty_legacy_fields(
    authed_client: AsyncClient, session_factory, file_storage, registry, resolver
) -> None:
    from engine.bibliography import normalize_item

    resolver.outcome = lambda _p, id: ResolveResult(normalize_item(RECORD, id=id), "verified", "doi")
    project_id = await _project(authed_client)
    source = await _attach(authed_client, project_id)
    typed = await authed_client.patch(
        f"/api/v1/projects/{project_id}/sources/{source['id']}", json={"authors": "Maglio et al.", "year": "2009", "url": ""}
    )
    assert typed.status_code == 200, typed.text
    assert await _runner(session_factory, file_storage, registry).run_next(asyncio.Event()) is True
    stored = await _source(authed_client, project_id, source["id"])
    assert (stored["authors"], stored["year"]) == ("Maglio et al.", "2009")  # what the user typed
    assert stored["doi"] == RECORD["DOI"] and stored["url"] == f"https://doi.org/{RECORD['DOI']}"  # were empty


async def test_a_resolved_record_with_a_huge_author_list_is_capped_and_round_trips(
    authed_client: AsyncClient, session_factory, file_storage, registry, resolver
) -> None:
    from engine.bibliography import normalize_item

    project_id = await _project(authed_client)
    source = await _attach(authed_client, project_id)
    authors = [{"family": f"Physicist{i}", "given": "A. B."} for i in range(2900)]
    resolver.outcome = lambda _p, id: ResolveResult(
        normalize_item({**RECORD, "author": authors}, id=id), "verified", "doi"
    )
    assert await _runner(session_factory, file_storage, registry).run_next(asyncio.Event()) is True
    stored = await _source(authed_client, project_id, source["id"])
    names = stored["bibRecord"]["author"]
    assert len(names) <= 200 and names[-1] == {"literal": "others"} and names[0]["family"] == "Physicist0"
    resent = await authed_client.patch(
        f"/api/v1/projects/{project_id}/sources/{source['id']}", json={"bibRecord": stored["bibRecord"]}
    )
    assert resent.status_code == 200, resent.text
    assert resent.json()["bibRecord"]["author"] == names


async def test_an_owner_key_that_does_not_decrypt_skips_the_llm_step(
    authed_client: AsyncClient, session_factory, file_storage
) -> None:
    from cryptography.fernet import Fernet

    from api.core.secrets import LlmKeyCipher
    from api.infrastructure.db.models import UserRecord

    resolver = FakeResolver(_found())
    env = {"AUTOGENBOOK_LLM_BASE_URL": "http://llm.local/v1", "AUTOGENBOOK_LLM_API_KEY": "deployment"}
    registry = SourceJobRegistry([BibliographyJob(resolver_factory=resolver.factory, env=env)])
    project_id = await _project(authed_client)
    await _attach(authed_client, project_id)
    async with session_factory() as session:
        await session.execute(update(UserRecord).values(
            llm_api_key_encrypted=LlmKeyCipher(Fernet.generate_key().decode()).encrypt("user-key"),
            llm_api_key_last4="-key",
        ))
        await session.commit()
    settings = _settings(llm_key_encryption_key=Fernet.generate_key().decode(), llm_key_policy="optional")
    runner = SourceJobRunner(session_factory, file_storage, settings, registry, "worker-1")
    assert await runner.run_next(asyncio.Event()) is True
    assert resolver.llm_given == [False]  # never the deployment key in its place


@pytest.mark.parametrize("found", [False, True])
async def test_no_key_under_required_skips_the_llm_step_and_says_so(
    authed_client: AsyncClient, session_factory, file_storage, found: bool
) -> None:
    """Issue #481: an uploader without a key under `required` gets lookups but no model reading the
    file, never the deployment key; a source left without a record says why."""
    from cryptography.fernet import Fernet

    outcome = _found() if found else (lambda _p, _id: ResolveResult(None, "missing"))
    resolver = FakeResolver(outcome)
    env = {"AUTOGENBOOK_LLM_BASE_URL": "http://llm.local/v1", "AUTOGENBOOK_LLM_API_KEY": "deployment"}
    registry = SourceJobRegistry([BibliographyJob(resolver_factory=resolver.factory, env=env)])
    project_id = await _project(authed_client)
    source = await _attach(authed_client, project_id)
    settings = _settings(llm_key_encryption_key=Fernet.generate_key().decode(), llm_key_policy="required")
    runner = SourceJobRunner(session_factory, file_storage, settings, registry, "worker-1")
    assert await runner.run_next(asyncio.Event()) is True
    assert resolver.llm_given == [False]
    listed = await _source(authed_client, project_id, source["id"])
    [bib_job] = [j for j in listed["jobs"] if j["kind"] == KIND]
    if found:  # a lookup found it: nothing to explain
        assert (listed["bibStatus"], bib_job["reason"]) == ("verified", None)
    else:
        assert (listed["bibStatus"], bib_job["status"], bib_job["reason"]) == ("missing", "succeeded", "no_llm_key")
        assert bib_job["note"] == "no usable LLM API key to read the file with"


def _doi_transport(responses: dict[str, httpx.Response]) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        return responses.get(unquote(str(request.url)), httpx.Response(404))

    return httpx.MockTransport(handler)


@pytest.fixture
def lookup_resolver(app) -> Callable[..., None]:
    def install(*, lookup: bool = True, responses: dict[str, httpx.Response] | None = None) -> None:
        settings = BibSettings(lookup=lookup, cache_dir=None, openalex=False)

        async def dependency():
            http = BibHttp(settings, transport=_doi_transport(responses or {}), pace=False, sleep=_no_sleep)
            async with Resolver(settings, http=http) as resolver:
                yield resolver

        app.dependency_overrides[get_bib_resolver] = dependency

    return install


async def _no_sleep(_seconds: float) -> None:
    return None


async def test_lookup_returns_a_record_without_storing_it(
    authed_client: AsyncClient, lookup_resolver
) -> None:
    lookup_resolver(responses={
        "https://doi.org/10.1007/s11747-007-0058-9": httpx.Response(200, json={**RECORD, "id": "ignored"}),
    })
    project_id = await _project(authed_client)
    source = await _attach(authed_client, project_id)
    url = f"/api/v1/projects/{project_id}/sources/{source['id']}/bibliography/lookup"
    response = await authed_client.post(url, json={"doi": "https://doi.org/10.1007/S11747-007-0058-9"})
    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["status"], body["source"]) == ("verified", "doi")
    assert body["record"]["id"] == source["kbSourceId"] and body["record"]["title"] == RECORD["title"]
    assert (await _source(authed_client, project_id, source["id"]))["bibStatus"] == "missing"


async def test_a_looked_up_record_saved_unchanged_stays_verified(
    authed_client: AsyncClient, lookup_resolver
) -> None:
    """Quick fill from a DOI, saved as is: `verified` from `doi`. Any edit, a
    forged token or a token of another source makes it the user's (`manual`)."""
    lookup_resolver(responses={
        "https://doi.org/10.1007/s11747-007-0058-9": httpx.Response(200, json={**RECORD, "id": "ignored"}),
    })
    project_id = await _project(authed_client)
    source = await _attach(authed_client, project_id)
    base = f"/api/v1/projects/{project_id}/sources/{source['id']}"
    found = (await authed_client.post(f"{base}/bibliography/lookup", json={"doi": "10.1007/s11747-007-0058-9"})).json()
    assert found["lookupToken"]

    async def save(record: dict, token: str | None) -> dict:
        response = await authed_client.patch(base, json={"bibRecord": record, "bibLookupToken": token})
        assert response.status_code == 200, response.text
        return response.json()

    saved = await save(found["record"], found["lookupToken"])
    assert (saved["bibStatus"], saved["bibSource"]) == ("verified", "doi")
    edited = await save({**found["record"], "title": found["record"]["title"] + " (2nd ed.)"}, found["lookupToken"])
    assert (edited["bibStatus"], edited["bibSource"]) == ("manual", "user")
    for malformed in ("doi.é", "doi." + "g" * 64, "url." + "0" * 64):
        bad = await authed_client.patch(base, json={"bibRecord": found["record"], "bibLookupToken": malformed})
        assert bad.status_code == 422, bad.text
    forged = await save(found["record"], "doi." + "0" * 64)
    assert (forged["bibStatus"], forged["bibSource"]) == ("manual", "user")
    renamed = await save(found["record"], "isbn." + found["lookupToken"].split(".", 1)[1])
    assert renamed["bibStatus"] == "manual"
    other = await _attach(authed_client, project_id, filename="other.pdf")
    elsewhere = await authed_client.patch(
        f"/api/v1/projects/{project_id}/sources/{other['id']}",
        json={"bibRecord": found["record"], "bibLookupToken": found["lookupToken"]},
    )
    assert elsewhere.json()["bibStatus"] == "manual"  # the token names the record of one source
    bibtex = (await authed_client.post(
        f"{base}/bibliography/lookup", json={"bibtex": "@book{x, title={A Book}, author={Doe, Jane}, year={2020}}"}
    )).json()
    assert bibtex["lookupToken"] is None


async def test_lookup_errors(authed_client: AsyncClient, lookup_resolver) -> None:
    lookup_resolver(responses={"https://doi.org/10.1000/flaky": httpx.Response(503)})
    project_id = await _project(authed_client)
    source = await _attach(authed_client, project_id)
    url = f"/api/v1/projects/{project_id}/sources/{source['id']}/bibliography/lookup"

    assert (await authed_client.post(url, json={"doi": "not a doi"})).status_code == 422
    assert (await authed_client.post(url, json={"isbn": "978-0-00-000000-1"})).status_code == 422  # checksum
    assert (await authed_client.post(url, json={})).status_code == 422
    assert (await authed_client.post(url, json={"doi": "10.1000/x", "isbn": "0306406152"})).status_code == 422
    not_found = await authed_client.post(url, json={"doi": "10.1000/nothing"})
    assert not_found.status_code == 404 and not_found.json()["code"] == "bib_record_not_found"
    flaky = await authed_client.post(url, json={"doi": "10.1000/flaky"})
    assert flaky.status_code == 503 and flaky.json()["code"] == "bib_lookup_unavailable"
    assert (await authed_client.post(
        f"/api/v1/projects/{project_id}/sources/{uuid.uuid4()}/bibliography/lookup", json={"doi": "10.1000/x"}
    )).status_code == 404


async def test_lookup_when_disabled_still_reads_bibtex(authed_client: AsyncClient, lookup_resolver) -> None:
    lookup_resolver(lookup=False)
    project_id = await _project(authed_client)
    source = await _attach(authed_client, project_id)
    url = f"/api/v1/projects/{project_id}/sources/{source['id']}/bibliography/lookup"
    disabled = await authed_client.post(url, json={"arxiv": "2210.03629"})
    assert disabled.status_code == 503 and disabled.json()["code"] == "bib_lookup_disabled"

    bibtex = "@book{vargo2016, title={Service-Dominant Logic}, author={Vargo, Stephen L. and Lusch, Robert F.}, year={2016}, publisher={Cambridge University Press}}"
    response = await authed_client.post(url, json={"bibtex": bibtex})
    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["status"], body["source"]) == ("manual", "bibtex")
    assert body["record"]["id"] == source["kbSourceId"] and body["record"]["type"] == "book"
    assert body["record"]["author"][0] == {"family": "Vargo", "given": "Stephen L."}
    broken = await authed_client.post(url, json={"bibtex": "not bibtex at all"})
    assert broken.status_code == 422 and broken.json()["code"] == "invalid_bibtex"


async def test_lookups_are_rate_limited_per_user(app, authed_client: AsyncClient, lookup_resolver) -> None:
    from api.application.bibliography import LookupLimiter
    from api.presentation.routers.sources import get_lookup_limiter

    lookup_resolver()
    limiter = LookupLimiter(2)
    app.dependency_overrides[get_lookup_limiter] = lambda: limiter
    project_id = await _project(authed_client)
    source = await _attach(authed_client, project_id)
    url = f"/api/v1/projects/{project_id}/sources/{source['id']}/bibliography/lookup"
    assert [(await authed_client.post(url, json={"doi": "10.1000/none"})).status_code for _ in range(2)] == [404, 404]
    limited = await authed_client.post(url, json={"isbn": "0306406152"})
    assert limited.status_code == 429 and limited.json()["code"] == "too_many_lookups"
    bibtex = await authed_client.post(url, json={"bibtex": "@book{k, title={Still fine}}"})
    assert bibtex.status_code == 200  # no outside service, no limit


def test_lookup_limiter_window_slides() -> None:
    from api.application.bibliography import LookupLimiter
    from api.core.errors import TooManyRequests

    now = [0.0]
    limiter = LookupLimiter(1, clock=lambda: now[0])
    user, other = uuid.uuid4(), uuid.uuid4()
    limiter.acquire(user)
    limiter.acquire(other)
    with pytest.raises(TooManyRequests):
        limiter.acquire(user)
    now[0] = 60.0
    limiter.acquire(user)


async def test_the_api_process_shares_one_lookup_resolver() -> None:
    from api.application.bibliography import LookupResolver

    holder = LookupResolver()
    first = holder.get()
    assert holder.get() is first
    await holder.aclose()
    assert holder.get() is not first
    await holder.aclose()


# ------------------------------------------------------- worker staging


def test_staging_writes_the_sidecar_only_for_a_record(tmp_path: Path) -> None:
    from api.domain.models import Source, SourceStatus, SourceType

    source = Source(
        id=uuid.uuid4(), project_id=uuid.uuid4(), file_id=uuid.uuid4(), source_type=SourceType.pdf,
        authors=None, year=None, doi=None, url=None, description=None, chunks_count=None,
        status=SourceStatus.ready, created_at=None, deleted_at=None,  # type: ignore[arg-type]
        bib_record={**RECORD, "id": "kb_x"}, bib_status=BibStatus.suggested, bib_source="crossref-search",
    )
    _stage_bib_record(tmp_path, source)
    data = json.loads((tmp_path / SIDECAR_NAME).read_text(encoding="utf-8"))
    assert data == {"record": {**RECORD, "id": "kb_x"}, "status": "suggested", "source": "crossref-search"}
    sidecar = read_sidecar(tmp_path / SIDECAR_NAME, id="kb_y")
    assert sidecar is not None and sidecar.status == "suggested" and sidecar.csl["id"] == "kb_y"

    source.bib_record, source.bib_status, source.bib_source = None, BibStatus.missing, None
    _stage_bib_record(tmp_path, source)  # a stale sidecar from an earlier attempt goes
    assert not (tmp_path / SIDECAR_NAME).exists()



# ------------------------------------------------------------- migration


@requires_postgres
def test_migration_backfills_missing_and_queues_a_job_per_live_source(monkeypatch: pytest.MonkeyPatch) -> None:
    """0030 up on a database at 0029: every source `missing`, one queued
    `bibliography` job per live source with a readable file; down again."""
    import sqlalchemy as sa
    from alembic import command
    from alembic.config import Config

    repo = Path(__file__).resolve().parents[2]
    url = TEST_DATABASE_URL.replace("+asyncpg", "+psycopg")
    monkeypatch.setenv("DATABASE_URL", url)
    get_settings.cache_clear()
    engine = sa.create_engine(url)
    # No ini file: alembic's env.py would `fileConfig` it, which disables every
    # existing logger for the rest of the test session.
    config = Config()
    config.set_main_option("script_location", str(repo / "api" / "infrastructure" / "db" / "alembic"))

    def reset() -> None:
        with engine.begin() as conn:
            conn.execute(sa.text("DROP SCHEMA public CASCADE"))
            conn.execute(sa.text("CREATE SCHEMA public"))

    reset()
    try:
        command.upgrade(config, "0029_project_language")
        add_migration_account(engine)
        project, gone_project = uuid.uuid4(), uuid.uuid4()
        files = {name: uuid.uuid4() for name in ("a.pdf", "b.MD", "c.png", "d.pdf", "e.pdf")}
        sources = {name: uuid.uuid4() for name in files}
        with engine.begin() as conn:
            for pid, deleted in ((project, None), (gone_project, "now()")):
                conn.execute(sa.text(
                    "INSERT INTO projects (id, title, subtitle, authors, topic, target_audience, total_pages_budget, "
                    "equation_frequency_level, do_consider_outline, do_consider_previous_sections, output_format, "
                    "max_outline_levels, llm_model, deleted_at) "
                    "VALUES (:id, 't', 's', '[]', 'x', 'graduate', 10, 1, true, true, 'markdown', 3, 'm', "
                    f"{deleted or 'NULL'})"
                ), {"id": pid})
            for name, fid in files.items():
                conn.execute(sa.text(
                    "INSERT INTO files (id, storage_key, filename, content_type, size_bytes, sha256, kind, kb_eligible, created_at) "
                    "VALUES (:id, :key, :name, 'application/pdf', 1, :sha, 'upload', true, now())"
                ), {"id": fid, "key": f"k/{name}", "name": name, "sha": "0" * 64})
            rows = {
                "a.pdf": (project, files["a.pdf"], None),
                "b.MD": (project, files["b.MD"], None),
                "c.png": (project, files["c.png"], None),  # not a document the resolver reads
                "d.pdf": (project, None, "now()"),  # removed source
                "e.pdf": (gone_project, files["e.pdf"], None),  # source of a deleted project
            }
            for name, (pid, fid, deleted) in rows.items():
                conn.execute(sa.text(
                    "INSERT INTO project_sources (id, project_id, file_id, source_type, status, created_at, deleted_at) "
                    f"VALUES (:id, :pid, :fid, 'pdf', 'ready', now(), {deleted or 'NULL'})"
                ), {"id": sources[name], "pid": pid, "fid": fid})

        command.upgrade(config, "0030_source_bibliography")
        with engine.connect() as conn:
            statuses = set(conn.execute(sa.text("SELECT DISTINCT bib_status FROM project_sources")).scalars())
            jobs = conn.execute(sa.text(
                "SELECT source_id, project_id, kind, status, attempts, max_attempts, payload FROM source_jobs"
            )).all()
            assert conn.execute(sa.text("SELECT count(*) FROM project_sources WHERE bib_record IS NOT NULL")).scalar() == 0
        assert statuses == {"missing"}
        assert sorted((j.source_id for j in jobs), key=str) == sorted((sources["a.pdf"], sources["b.MD"]), key=str)
        assert {(j.kind, j.status, j.attempts, j.max_attempts, json.dumps(j.payload)) for j in jobs} == {
            ("bibliography", "queued", 0, 3, "{}")
        }
        with pytest.raises(sa.exc.IntegrityError), engine.begin() as conn:
            conn.execute(sa.text("UPDATE project_sources SET bib_status = 'bogus'"))

        command.downgrade(config, "0029_project_language")
        with engine.connect() as conn:
            columns = set(conn.execute(sa.text(
                "SELECT column_name FROM information_schema.columns WHERE table_name = 'project_sources'"
            )).scalars())
            assert not {c for c in columns if c.startswith("bib_")}
            assert conn.execute(sa.text("SELECT count(*) FROM source_jobs")).scalar() == 0
        command.upgrade(config, "head")
    finally:
        reset()
        engine.dispose()
        get_settings.cache_clear()


@requires_postgres
def test_migration_0034_resolves_suggested_records_again(monkeypatch: pytest.MonkeyPatch) -> None:
    """0034 (issue #241): a nameless LLM guess is cleared to `missing`; every
    live `suggested` source without an active `bibliography` job gets one;
    `manual`/`verified` rows, removed sources and deleted projects are left alone."""
    import sqlalchemy as sa
    from alembic import command
    from alembic.config import Config

    repo = Path(__file__).resolve().parents[2]
    url = TEST_DATABASE_URL.replace("+asyncpg", "+psycopg")
    monkeypatch.setenv("DATABASE_URL", url)
    get_settings.cache_clear()
    engine = sa.create_engine(url)
    config = Config()
    config.set_main_option("script_location", str(repo / "api" / "infrastructure" / "db" / "alembic"))

    def reset() -> None:
        with engine.begin() as conn:
            conn.execute(sa.text("DROP SCHEMA public CASCADE"))
            conn.execute(sa.text("CREATE SCHEMA public"))

    named = {"type": "book", "title": "This Is Service Design Doing", "author": [{"family": "Stickdorn"}]}
    nameless = {"type": "book", "title": "Online Companion", "issued": {"date-parts": [[2018]]}}
    rows = {  # name: (status, source, record, deleted source, deleted project, active job)
        "search": ("suggested", "crossref-search", named, False, False, False),
        "named-llm": ("suggested", "llm", named, False, False, False),
        "nameless-llm": ("suggested", "llm", nameless, False, False, False),
        "busy": ("suggested", "crossref-search", named, False, False, True),
        "manual": ("manual", "user", named, False, False, False),
        "verified": ("verified", "doi", named, False, False, False),
        "removed": ("suggested", "crossref-search", named, True, False, False),
        "gone-project": ("suggested", "crossref-search", named, False, True, False),
    }
    ids = {name: uuid.uuid4() for name in rows}
    reset()
    try:
        command.upgrade(config, "0033_source_figures")
        add_migration_account(engine)
        project, gone_project = uuid.uuid4(), uuid.uuid4()
        with engine.begin() as conn:
            for pid, deleted in ((project, None), (gone_project, "now()")):
                conn.execute(sa.text(
                    "INSERT INTO projects (id, title, subtitle, authors, topic, target_audience, total_pages_budget, "
                    "equation_frequency_level, do_consider_outline, do_consider_previous_sections, output_format, "
                    "max_outline_levels, llm_model, deleted_at) "
                    "VALUES (:id, 't', 's', '[]', 'x', 'graduate', 10, 1, true, true, 'markdown', 3, 'm', "
                    f"{deleted or 'NULL'})"
                ), {"id": pid})
            for name, (status, source, record, removed, in_gone, busy) in rows.items():
                fid = uuid.uuid4()
                conn.execute(sa.text(
                    "INSERT INTO files (id, storage_key, filename, content_type, size_bytes, sha256, kind, kb_eligible, created_at) "
                    "VALUES (:id, :key, :name, 'application/pdf', 1, :sha, 'upload', true, now())"
                ), {"id": fid, "key": f"k/{name}", "name": f"{name}.pdf", "sha": "0" * 64})
                conn.execute(sa.text(
                    "INSERT INTO project_sources (id, project_id, file_id, source_type, status, created_at, deleted_at, "
                    "bib_status, bib_source, bib_record, bib_resolved_at) "
                    f"VALUES (:id, :pid, :fid, 'pdf', 'ready', now(), {'now()' if removed else 'NULL'}, :status, :source, "
                    "CAST(:record AS jsonb), now())"
                ), {"id": ids[name], "pid": gone_project if in_gone else project, "fid": fid, "status": status,
                    "source": source, "record": json.dumps(record)})
                if busy:
                    conn.execute(sa.text(
                        "INSERT INTO source_jobs (id, project_id, source_id, kind, status, max_attempts) "
                        "VALUES (:id, :pid, :sid, 'bibliography', 'running', 3)"
                    ), {"id": uuid.uuid4(), "pid": project, "sid": ids[name]})

        command.upgrade(config, "0034_resolve_suggested_records")
        with engine.connect() as conn:
            queued = set(conn.execute(sa.text(
                "SELECT source_id FROM source_jobs WHERE kind = 'bibliography' AND status = 'queued'"
            )).scalars())
            # Not before the previous workers, which resolve by the old rules, are gone (a rollout).
            ahead = conn.execute(sa.text(
                "SELECT min(available_at) - now() FROM source_jobs WHERE kind = 'bibliography' AND status = 'queued'"
            )).scalar_one()
            states = {
                row.id: (row.bib_status, row.bib_source, row.bib_record)
                for row in conn.execute(sa.text("SELECT id, bib_status, bib_source, bib_record FROM project_sources"))
            }
            cleared_at = conn.execute(
                sa.text("SELECT bib_resolved_at FROM project_sources WHERE id = :id"), {"id": ids["nameless-llm"]}
            ).scalar()
        assert queued == {ids["search"], ids["named-llm"]}
        assert ahead.total_seconds() > 19 * 60
        assert states[ids["nameless-llm"]] == ("missing", None, None) and cleared_at is None
        assert states[ids["named-llm"]] == ("suggested", "llm", named)
        assert states[ids["manual"]][0] == "manual" and states[ids["verified"]][0] == "verified"
        command.downgrade(config, "0033_source_figures")
        command.upgrade(config, "head")
    finally:
        reset()
        engine.dispose()
        get_settings.cache_clear()
