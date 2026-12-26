"""A citation check on demand (issue #386, A4): `POST /projects/{id}/citation-checks` queues a
`citation_check` run - the check a run ends with, on the sections' text as it is now, in the last
run's work directory - whose import writes back only the citations' evidence and the check's
review cards, never the text, and nothing for a section edited while it was being checked."""

from __future__ import annotations

import uuid
from pathlib import Path

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from api.application import graph_import
from api.core.settings import get_settings
from api.domain.models import RunOptions
from api.infrastructure.cli import book_command
from api.infrastructure.db.comment_repository import SqlAlchemyCommentRepository
from api.infrastructure.db.outline_repository import SqlAlchemyOutlineRepository
from api.infrastructure.db.repositories import SqlAlchemyProjectRepository
from api.infrastructure.storage.memory import InMemoryFileStorage
from test_regenerate_and_export import _create_node, _create_project, _run_full, _settings

from api.application.runs import GenerationService
from api.infrastructure.db.file_repository import SqlAlchemyFileRepository
from api.infrastructure.db.run_artifact_repository import SqlAlchemyRunArtifactRepository
from api.infrastructure.db.run_repository import SqlAlchemyRunEventRepository, SqlAlchemyRunRepository
from api.infrastructure.db.source_repository import SqlAlchemySourceRepository
from api.infrastructure.queue.postgres import SqlAlchemyRunQueue


async def _drive_generation(run_id: str, session_factory, storage, settings):
    """As `test_regenerate_and_export`'s, with the comment repository the worker wires in (the
    check's review cards)."""
    async with session_factory() as session:
        run = await SqlAlchemyRunQueue(session).claim("test-worker")
        assert run is not None and str(run.id) == run_id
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
            comment_repository=SqlAlchemyCommentRepository(session),
            settings=settings,
            drain_poll_interval_s=0.05,
            worker_id="test-worker",
        )
        return await service.execute(run)

FLAGGED = "Widgets are UNSUPPORTED blue [kb_1]."


async def _book(authed_client: AsyncClient, session_factory, file_storage, settings) -> tuple[str, dict, dict, dict]:
    project_id = (await _create_project(authed_client))["id"]
    upload = await authed_client.post(
        "/api/v1/files", files={"file": ("notes.md", b"# Notes\n\nService systems.\n", "text/markdown")}
    )
    created = await authed_client.post(f"/api/v1/projects/{project_id}/sources", json={"fileId": upload.json()["id"]})
    assert created.status_code == 201, created.text
    node_a = await _create_node(authed_client, project_id, "Chapter A")
    node_b = await _create_node(authed_client, project_id, "Chapter B")
    base = await _run_full(authed_client, project_id, session_factory, file_storage, settings)
    return project_id, node_a, node_b, base


async def _node(authed_client: AsyncClient, project_id: str, node_id: str) -> dict:
    response = await authed_client.get(f"/api/v1/projects/{project_id}/outline/{node_id}")
    assert response.status_code == 200, response.text
    return response.json()


async def _cards(authed_client: AsyncClient, project_id: str, node_id: str) -> list[dict]:
    response = await authed_client.get(f"/api/v1/projects/{project_id}/outline/{node_id}/comments?limit=200")
    assert response.status_code == 200, response.text
    return [c for c in response.json()["items"] if c["kind"] == "review"]


async def test_a_section_check_writes_back_its_evidence_and_cards_but_never_the_text(
    app, authed_client: AsyncClient, session_factory: async_sessionmaker[AsyncSession],
    file_storage: InMemoryFileStorage, tmp_path: Path,
) -> None:
    settings = _settings(tmp_path)
    app.dependency_overrides[get_settings] = lambda: settings
    project_id, node_a, node_b, _base = await _book(authed_client, session_factory, file_storage, settings)
    before = await _node(authed_client, project_id, node_a["id"])
    assert "[kb_1]" in before["contentMarkdown"]
    edited = before["contentMarkdown"].rstrip() + f"\n\n{FLAGGED}\n"
    patched = await authed_client.patch(
        f"/api/v1/projects/{project_id}/outline/{node_a['id']}", json={"contentMarkdown": edited}
    )
    assert patched.status_code == 200, patched.text
    untouched_b = await _node(authed_client, project_id, node_b["id"])

    response = await authed_client.post(f"/api/v1/projects/{project_id}/citation-checks", json={"nodeId": node_a["id"]})
    assert response.status_code == 202, response.text
    queued = response.json()
    assert queued["kind"] == "citation_check" and queued["targetNodeId"] == node_a["id"]
    assert queued["options"]["checkKeys"] == ["1"]
    again = await authed_client.post(f"/api/v1/projects/{project_id}/citation-checks", json={})
    assert again.status_code == 409 and again.json()["code"] == "check_active"

    finished = await _drive_generation(queued["id"], session_factory, file_storage, settings)
    assert finished.status.value == "succeeded", finished.error

    after = await _node(authed_client, project_id, node_a["id"])
    # The text is never written: same text, same hash (the row's `updatedAt` may move with the
    # evidence it now stores, as for any write of the node).
    assert after["contentMarkdown"] == edited and after["contentHash"] == patched.json()["contentHash"]
    assert await _node(authed_client, project_id, node_b["id"]) == untouched_b
    evidence = (await authed_client.get(f"/api/v1/projects/{project_id}/outline/{node_a['id']}/citation-evidence")).json()
    [kb_1] = [c for c in evidence["citations"] if c["id"] == "kb_1"]
    assert sorted(c["verdict"] for c in kb_1["checks"]) == ["supported", "unsupported"]
    assert all(c["span"] in edited for c in kb_1["checks"])
    [card] = await _cards(authed_client, project_id, node_a["id"])
    assert card["payload"]["type"] == "unsupported_citation" and card["status"] == "open"
    assert edited[card["anchor"]["start"]:card["anchor"]["end"]] in FLAGGED

    # The author fixes the sentence and asks again: the card goes, the evidence follows the text.
    fixed = edited.replace(FLAGGED, "Widgets are blue [kb_1].")
    assert (await authed_client.patch(
        f"/api/v1/projects/{project_id}/outline/{node_a['id']}", json={"contentMarkdown": fixed}
    )).status_code == 200
    second = await authed_client.post(f"/api/v1/projects/{project_id}/citation-checks", json={})
    assert second.status_code == 202 and second.json()["options"]["checkKeys"] == ["1", "2"]
    finished = await _drive_generation(second.json()["id"], session_factory, file_storage, settings)
    assert finished.status.value == "succeeded", finished.error
    assert await _cards(authed_client, project_id, node_a["id"]) == []
    evidence = (await authed_client.get(f"/api/v1/projects/{project_id}/outline/{node_a['id']}/citation-evidence")).json()
    [kb_1] = [c for c in evidence["citations"] if c["id"] == "kb_1"]
    assert {c["verdict"] for c in kb_1["checks"]} == {"supported"}


async def test_a_section_edited_while_it_was_checked_is_left_as_it_is(
    app, authed_client: AsyncClient, session_factory: async_sessionmaker[AsyncSession],
    file_storage: InMemoryFileStorage, tmp_path: Path,
) -> None:
    settings = _settings(tmp_path)
    app.dependency_overrides[get_settings] = lambda: settings
    project_id, node_a, _node_b, base = await _book(authed_client, session_factory, file_storage, settings)
    current = await _node(authed_client, project_id, node_a["id"])
    out = Path(settings.runs_dir) / base["id"] / book_command.OUT_DIRNAME
    (out / "section_citations").mkdir(exist_ok=True)
    (out / "section_citations" / "1.json").write_text('{"version": 1, "citations": []}', encoding="utf-8")
    async with session_factory() as session:
        project = await SqlAlchemyProjectRepository(session).get(uuid.UUID(project_id))
        done, skipped, failed = await graph_import.import_citation_check(
            project, out.parent, {"1": "not the hash of its text", "9-9": "x"},
            SqlAlchemyOutlineRepository(session), comment_repository=SqlAlchemyCommentRepository(session),
        )
    assert (done, skipped, failed) == ([], ["1", "9-9"], [])
    assert await _node(authed_client, project_id, node_a["id"]) == current


async def test_a_check_needs_text_and_the_outline_of_the_last_run(
    app, authed_client: AsyncClient, session_factory: async_sessionmaker[AsyncSession],
    file_storage: InMemoryFileStorage, tmp_path: Path,
) -> None:
    settings = _settings(tmp_path)
    app.dependency_overrides[get_settings] = lambda: settings
    project_id = (await _create_project(authed_client))["id"]
    await _create_node(authed_client, project_id, "Chapter A")
    none_yet = await authed_client.post(f"/api/v1/projects/{project_id}/citation-checks", json={})
    assert none_yet.status_code == 409  # no run to check against
    await _run_full(authed_client, project_id, session_factory, file_storage, settings)
    empty = await _create_node(authed_client, project_id, "Chapter B")
    changed = await authed_client.post(f"/api/v1/projects/{project_id}/citation-checks", json={})
    assert changed.status_code == 409 and changed.json()["code"] == "outline_changed"
    await _run_full(authed_client, project_id, session_factory, file_storage, settings)
    cleared = await authed_client.patch(f"/api/v1/projects/{project_id}/outline/{empty['id']}", json={"contentMarkdown": ""})
    assert cleared.status_code == 200, cleared.text
    nothing = await authed_client.post(f"/api/v1/projects/{project_id}/citation-checks", json={"nodeId": empty["id"]})
    assert nothing.status_code == 409 and nothing.json()["code"] == "nothing_to_check"
    missing = await authed_client.post(
        f"/api/v1/projects/{project_id}/citation-checks", json={"nodeId": "00000000-0000-0000-0000-000000000000"}
    )
    assert missing.status_code == 404


def test_a_check_takes_one_request_at_a_time_whatever_the_key_allows(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    argv, env, _cwd = book_command.build_command(
        tmp_path, RunOptions(outline="project", resume=True, check_citations=True, check_keys=["1", "2-1"]),
        settings, author="", llm_api_key="sk-user", concurrency=3,
    )
    assert argv[argv.index("--check-keys") + 1] == "1,2-1" and "--check-citations" in argv
    assert env["AUTOGENBOOK_CONCURRENCY"] == "1"


async def test_one_check_at_a_time_per_person_and_an_export_never_inherits_it(
    app, authed_client: AsyncClient, session_factory: async_sessionmaker[AsyncSession],
    file_storage: InMemoryFileStorage, tmp_path: Path,
) -> None:
    settings = _settings(tmp_path)
    app.dependency_overrides[get_settings] = lambda: settings
    project_a, *_rest = await _book(authed_client, session_factory, file_storage, settings)
    project_b, *_rest = await _book(authed_client, session_factory, file_storage, settings)
    first = await authed_client.post(f"/api/v1/projects/{project_a}/citation-checks", json={})
    assert first.status_code == 202, first.text
    # The same person's check in another book waits: each takes one request beside the key's budget.
    other = await authed_client.post(f"/api/v1/projects/{project_b}/citation-checks", json={})
    assert other.status_code == 409 and other.json()["code"] == "check_active"
    finished = await _drive_generation(first.json()["id"], session_factory, file_storage, settings)
    assert finished.status.value == "succeeded", finished.error
    artifacts = (await authed_client.get(f"/api/v1/runs/{finished.id}/artifacts")).json()["items"]
    assert artifacts == []  # nothing to download: the work directory's book is the base run's

    # An export asked of the check exports from the run it checked in, as an export.
    export = await authed_client.post(f"/api/v1/runs/{finished.id}/exports", json={"format": "latex"})
    assert export.status_code == 202, export.text
    body = export.json()
    assert body["kind"] == "export" and body["baseRunId"] == str(finished.base_run_id)
    assert body["options"]["checkKeys"] == []
    done = await _drive_generation(body["id"], session_factory, file_storage, settings)
    assert done.status.value == "succeeded" and not done.options.check_citations
    kinds = {a["kind"] for a in (await authed_client.get(f"/api/v1/runs/{done.id}/artifacts")).json()["items"]}
    assert "tex" in kinds


async def test_one_check_at_a_time_on_the_shared_key(
    app, authed_client: AsyncClient, authed_client_2: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession], file_storage: InMemoryFileStorage, tmp_path: Path,
) -> None:
    """Two people without a key of their own both check on the deployment's key: one check at a time
    there, or a book run on that key would lose a request to the second one."""
    settings = _settings(tmp_path)
    app.dependency_overrides[get_settings] = lambda: settings
    project_a, *_rest = await _book(authed_client, session_factory, file_storage, settings)
    project_b, *_rest = await _book(authed_client_2, session_factory, file_storage, settings)
    first = await authed_client.post(f"/api/v1/projects/{project_a}/citation-checks", json={})
    assert first.status_code == 202, first.text
    second = await authed_client_2.post(f"/api/v1/projects/{project_b}/citation-checks", json={})
    assert second.status_code == 409 and second.json()["code"] == "check_active"
