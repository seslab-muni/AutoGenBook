"""Coverage for issue #11: per-node regeneration (with an optional prompt
modifier) and LaTeX/PDF exports built on the CLI's own `--resume`, both
reusing a finished run's work directory instead of the CLI adapter having to
grow anything new - exercised over HTTP + a driven `GenerationService.execute`
like `test_run_artifacts_e2e.py`, plus the 409 guards that keep a
`regenerate`/`export` run from starting somewhere unsafe.
"""

from __future__ import annotations

import json
import shutil
import sys
import uuid
from pathlib import Path

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from dataclasses import replace as dataclass_replace
from datetime import datetime, timezone

from api.application.runs import GenerationService
from api.core.settings import Settings, get_settings
from api.domain.models import NodeStatus, Run, RunKind, RunStatus
from api.infrastructure.cli import book_command
from api.infrastructure.db.file_repository import SqlAlchemyFileRepository
from api.infrastructure.db.outline_repository import SqlAlchemyOutlineRepository
from api.infrastructure.db.provenance_repository import SqlAlchemyProvenanceRepository
from api.infrastructure.db.repositories import SqlAlchemyProjectRepository
from api.infrastructure.db.run_artifact_repository import SqlAlchemyRunArtifactRepository
from api.infrastructure.db.run_repository import (
    SqlAlchemyRunEventRepository,
    SqlAlchemyRunRepository,
)
from api.infrastructure.db.source_repository import SqlAlchemySourceRepository
from api.infrastructure.queue.postgres import SqlAlchemyRunQueue
from api.infrastructure.db.models import RunRecord
from sqlalchemy import update as sa_update
from api.infrastructure.storage.memory import InMemoryFileStorage

REPO_ROOT = Path(__file__).resolve().parents[2]
FAKE_CLI = Path(__file__).resolve().with_name("fake_cli.py")

MINIMAL_PROJECT = {
    "title": "Intro to Widgets",
    "subtitle": "A Practical Guide",
    "authors": ["Ada Lovelace"],
    "topic": "widgets",
}


def _settings(tmp_path: Path, **overrides) -> Settings:
    defaults = dict(
        cli_python=sys.executable,
        cli_entrypoint=str(FAKE_CLI),
        repo_root=str(REPO_ROOT),
        runs_dir=str(tmp_path),
    )
    defaults.update(overrides)
    return Settings(**defaults)


async def _drive_generation(
    run_id: str, session_factory: async_sessionmaker[AsyncSession], storage, settings: Settings, *, provenance: bool = False
):
    async with session_factory() as session:
        # `claim` (not a plain `get`) so the row is actually `running`/
        # locked, matching what `execute` sees in production
        # (`api.worker.__main__._claim_and_execute`) - `heartbeat`/
        # `finalize`'s compare-and-set (issue #52/#56) is conditional on
        # that.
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
            settings=settings,
            drain_poll_interval_s=0.05,
            worker_id="test-worker",
            provenance=SqlAlchemyProvenanceRepository(session) if provenance else None,
        )
        return await service.execute(run)


async def test_regenerate_and_export_stage_the_records_as_they_are_now(
    app,
    authed_client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    file_storage: InMemoryFileStorage,
    tmp_path: Path,
) -> None:
    """Issue #175: both reuse the base run's kb/, so a record entered (or
    cleared) after the base run must still reach `record.csl.json`; and a
    source attached since is staged there (issue #466)."""
    settings = _settings(tmp_path)
    app.dependency_overrides[get_settings] = lambda: settings
    project_id = (await _create_project(authed_client))["id"]
    node = await _create_node(authed_client, project_id, "Chapter A")
    upload = await authed_client.post(
        "/api/v1/files", files={"file": ("notes.md", b"# Notes\n\nService systems.\n", "text/markdown")}
    )
    source = (await authed_client.post(
        f"/api/v1/projects/{project_id}/sources", json={"fileId": upload.json()["id"]}
    )).json()
    base_run = await _run_full(authed_client, project_id, session_factory, file_storage, settings)
    sidecar = Path(settings.runs_dir) / base_run["id"] / "kb" / source["id"] / "record.csl.json"
    assert sidecar.parent.is_dir() and not sidecar.exists()

    record = {"type": "book", "title": "Service-Dominant Logic"}
    patched = await authed_client.patch(
        f"/api/v1/projects/{project_id}/sources/{source['id']}", json={"bibRecord": record}
    )
    assert patched.status_code == 200, patched.text
    late_upload = await authed_client.post(
        "/api/v1/files", files={"file": ("late.md", b"# Late\n\nAttached after the run.\n", "text/markdown")}
    )
    late = (await authed_client.post(
        f"/api/v1/projects/{project_id}/sources", json={"fileId": late_upload.json()["id"]}
    )).json()
    regen = await authed_client.post(f"/api/v1/projects/{project_id}/outline/{node['id']}/regenerate", json={})
    assert regen.status_code == 202, regen.text
    finished = await _drive_generation(regen.json()["id"], session_factory, file_storage, settings)
    assert finished.status.value == "succeeded", finished.error
    late_file = Path(settings.runs_dir) / base_run["id"] / "kb" / late["id"] / "late.md"
    assert late_file.read_bytes() == b"# Late\n\nAttached after the run.\n"
    staged = json.loads(sidecar.read_text(encoding="utf-8"))
    assert (staged["status"], staged["record"]["title"]) == ("manual", "Service-Dominant Logic")

    cleared = await authed_client.patch(
        f"/api/v1/projects/{project_id}/sources/{source['id']}", json={"bibRecord": None}
    )
    assert cleared.status_code == 200, cleared.text
    export = await authed_client.post(f"/api/v1/runs/{base_run['id']}/exports", json={"format": "latex"})
    assert export.status_code == 202, export.text
    finished = await _drive_generation(export.json()["id"], session_factory, file_storage, settings)
    assert finished.status.value == "succeeded", finished.error
    assert not sidecar.exists()


async def _create_project(authed_client: AsyncClient, **overrides) -> dict:
    payload = {**MINIMAL_PROJECT, **overrides}
    response = await authed_client.post("/api/v1/projects", json=payload)
    assert response.status_code == 201, response.text
    return response.json()


async def _create_node(authed_client: AsyncClient, project_id: str, title: str, **overrides) -> dict:
    payload = {"title": title, "targetPages": 2, **overrides}
    response = await authed_client.post(f"/api/v1/projects/{project_id}/outline", json=payload)
    assert response.status_code == 201, response.text
    return response.json()


async def _run_full(
    authed_client: AsyncClient,
    project_id: str,
    session_factory: async_sessionmaker[AsyncSession],
    storage,
    settings: Settings,
    **overrides,
) -> dict:
    response = await authed_client.post(
        f"/api/v1/projects/{project_id}/runs", json={"outline": "project", **overrides}
    )
    assert response.status_code == 202, response.text
    run = response.json()
    finished = await _drive_generation(run["id"], session_factory, storage, settings)
    assert finished.status.value == "succeeded", finished.error
    return run


async def _get_node(authed_client: AsyncClient, project_id: str, node_id: str) -> dict:
    response = await authed_client.get(f"/api/v1/projects/{project_id}/outline/{node_id}")
    assert response.status_code == 200
    return response.json()


async def test_regenerate_end_to_end_touches_only_the_target_node(
    app,
    authed_client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    file_storage: InMemoryFileStorage,
    tmp_path: Path,
) -> None:
    settings = _settings(tmp_path)
    app.dependency_overrides[get_settings] = lambda: settings

    project = await _create_project(authed_client)
    project_id = project["id"]
    node_a = await _create_node(authed_client, project_id, "Chapter A")
    node_b = await _create_node(authed_client, project_id, "Chapter B")

    base_run = await _run_full(authed_client, project_id, session_factory, file_storage, settings)

    node_a_before = await _get_node(authed_client, project_id, node_a["id"])
    node_b_before = await _get_node(authed_client, project_id, node_b["id"])
    assert node_a_before["contentMarkdown"].strip() != ""

    regen_response = await authed_client.post(
        f"/api/v1/projects/{project_id}/outline/{node_a['id']}/regenerate",
        json={"promptModifier": "add worked examples"},
    )
    assert regen_response.status_code == 202, regen_response.text
    regen_run = regen_response.json()
    assert regen_run["kind"] == "regenerate_section"
    assert regen_run["baseRunId"] == base_run["id"]
    assert regen_run["targetNodeId"] == node_a["id"]
    assert regen_run["options"]["resume"] is True
    assert regen_run["options"]["promptModifier"] == "add worked examples"

    # The node flips to "drafting" as soon as the run is created, before the
    # worker has even picked it up.
    node_a_drafting = await _get_node(authed_client, project_id, node_a["id"])
    assert node_a_drafting["status"] == "drafting"

    finished = await _drive_generation(regen_run["id"], session_factory, file_storage, settings)
    assert finished.status.value == "succeeded", finished.error

    events_response = await authed_client.get(f"/api/v1/runs/{regen_run['id']}/events?limit=1000")
    assert events_response.status_code == 200
    section_events = [e for e in events_response.json()["items"] if e["stage"] == "section"]
    assert len(section_events) == 1

    node_a_after = await _get_node(authed_client, project_id, node_a["id"])
    node_b_after = await _get_node(authed_client, project_id, node_b["id"])

    assert node_a_after["status"] == "compiled"
    assert "Writing instructions: add worked examples" in node_a_after["contentMarkdown"]
    assert node_a_after["contentMarkdown"] != node_a_before["contentMarkdown"]
    assert node_a_after["updatedAt"] != node_a_before["updatedAt"]

    assert node_b_after["contentMarkdown"] == node_b_before["contentMarkdown"]
    assert node_b_after["updatedAt"] == node_b_before["updatedAt"]

    # A backup of the previous section content was kept.
    work_dir = Path(settings.runs_dir) / base_run["id"]
    regen_history = list((work_dir / "out" / "regen_history").glob("*.md.prev"))
    assert len(regen_history) == 1

    # project.lastRunId re-chains onto the regenerate run.
    project_after = await authed_client.get(f"/api/v1/projects/{project_id}")
    assert project_after.json()["lastRunId"] == regen_run["id"]

    # New artifacts were uploaded for the regenerate run itself.
    artifacts_response = await authed_client.get(f"/api/v1/runs/{regen_run['id']}/artifacts")
    assert artifacts_response.status_code == 200
    kinds = {item["kind"] for item in artifacts_response.json()["items"]}
    assert "section" in kinds


async def test_export_end_to_end_does_not_regenerate_sections(
    app,
    authed_client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    file_storage: InMemoryFileStorage,
    tmp_path: Path,
) -> None:
    settings = _settings(tmp_path)
    app.dependency_overrides[get_settings] = lambda: settings

    project = await _create_project(authed_client)
    project_id = project["id"]
    node = await _create_node(authed_client, project_id, "Chapter A")

    base_run = await _run_full(authed_client, project_id, session_factory, file_storage, settings)
    node_before = await _get_node(authed_client, project_id, node["id"])

    export_response = await authed_client.post(
        f"/api/v1/runs/{base_run['id']}/exports", json={"format": "pdf"}
    )
    assert export_response.status_code == 202, export_response.text
    export_run = export_response.json()
    assert export_run["kind"] == "export"
    assert export_run["baseRunId"] == base_run["id"]
    assert export_run["targetNodeId"] is None
    assert export_run["options"]["exportTexOnly"] is True
    assert export_run["options"]["outputFormat"] == "pdf"

    finished = await _drive_generation(export_run["id"], session_factory, file_storage, settings)
    assert finished.status.value == "succeeded", finished.error

    events_response = await authed_client.get(f"/api/v1/runs/{export_run['id']}/events?limit=1000")
    section_events = [e for e in events_response.json()["items"] if e["stage"] == "section"]
    assert section_events == []

    artifacts_response = await authed_client.get(f"/api/v1/runs/{export_run['id']}/artifacts")
    kinds = {item["kind"] for item in artifacts_response.json()["items"]}
    assert {"tex", "pdf"} <= kinds

    node_after = await _get_node(authed_client, project_id, node["id"])
    assert node_after["contentMarkdown"] == node_before["contentMarkdown"]
    assert node_after["updatedAt"] == node_before["updatedAt"]

    # export doesn't chain project.lastRunId - a later regenerate should
    # still resolve its base run from the original full run.
    project_after = await authed_client.get(f"/api/v1/projects/{project_id}")
    assert project_after.json()["lastRunId"] == base_run["id"]


async def test_a_word_export_runs_with_export_docx_and_uploads_a_docx_artifact(
    app,
    authed_client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    file_storage: InMemoryFileStorage,
    tmp_path: Path,
) -> None:
    """Issue #364: `format: docx` builds a Word document through the same export run."""
    settings = _settings(tmp_path)
    app.dependency_overrides[get_settings] = lambda: settings
    project = await _create_project(authed_client)
    await _create_node(authed_client, project["id"], "Chapter A")
    base_run = await _run_full(authed_client, project["id"], session_factory, file_storage, settings)

    response = await authed_client.post(f"/api/v1/runs/{base_run['id']}/exports", json={"format": "docx"})
    assert response.status_code == 202, response.text
    assert response.json()["options"]["outputFormat"] == "docx"
    finished = await _drive_generation(response.json()["id"], session_factory, file_storage, settings)
    assert finished.status.value == "succeeded", finished.error
    artifacts = (await authed_client.get(f"/api/v1/runs/{response.json()['id']}/artifacts")).json()["items"]
    assert "docx" in {item["kind"] for item in artifacts}
    assert (await authed_client.post(f"/api/v1/runs/{base_run['id']}/exports", json={"format": "odt"})).status_code == 422


async def test_export_builds_from_the_text_as_edited_since_the_base_run(
    app,
    authed_client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    file_storage: InMemoryFileStorage,
    tmp_path: Path,
) -> None:
    """Issue #236: an export is built from every section's current text (an unlocked edit
    included), not from the base run's first draft."""
    settings = _settings(tmp_path)
    app.dependency_overrides[get_settings] = lambda: settings

    project = await _create_project(authed_client)
    project_id = project["id"]
    node_a = await _create_node(authed_client, project_id, "Chapter A")
    await _create_node(authed_client, project_id, "Chapter B")
    base_run = await _run_full(authed_client, project_id, session_factory, file_storage, settings)

    edited = "## Chapter A\n\nEdited in the Write view after the run.\n"
    response = await authed_client.patch(
        f"/api/v1/projects/{project_id}/outline/{node_a['id']}", json={"contentMarkdown": edited}
    )
    assert response.status_code == 200, response.text
    assert response.json()["contentLocked"] is False

    export_response = await authed_client.post(
        f"/api/v1/runs/{base_run['id']}/exports", json={"format": "pdf"}
    )
    assert export_response.status_code == 202, export_response.text
    finished = await _drive_generation(
        export_response.json()["id"], session_factory, file_storage, settings
    )
    assert finished.status.value == "succeeded", finished.error

    artifacts = (await authed_client.get(f"/api/v1/runs/{finished.id}/artifacts")).json()["items"]
    markdown = next(a for a in artifacts if a["kind"] == "markdown")
    text = (await authed_client.get(f"/api/v1/files/{markdown['fileId']}/content")).text
    assert "Edited in the Write view after the run." in text
    assert "Fake generated content for 2." in text  # the untouched section is kept as it was


async def _export_markdown(authed_client, base_run_id, session_factory, file_storage, settings):
    response = await authed_client.post(f"/api/v1/runs/{base_run_id}/exports", json={"format": "pdf"})
    assert response.status_code == 202, response.text
    finished = await _drive_generation(response.json()["id"], session_factory, file_storage, settings)
    assert finished.status.value == "succeeded", finished.error
    artifacts = (await authed_client.get(f"/api/v1/runs/{finished.id}/artifacts")).json()["items"]
    markdown = next(a for a in artifacts if a["kind"] == "markdown")
    events = (await authed_client.get(f"/api/v1/runs/{finished.id}/events?limit=1000")).json()["items"]
    text = (await authed_client.get(f"/api/v1/files/{markdown['fileId']}/content")).text
    return text, events


async def test_export_keeps_the_base_runs_text_when_the_outline_no_longer_maps_onto_it(
    app,
    authed_client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    file_storage: InMemoryFileStorage,
    tmp_path: Path,
) -> None:
    """Issue #236: a chapter inserted in front shifts every position, so the stored keys no
    longer name the base graph's nodes - nothing is written (no text lands in another
    section's file), and the export says so."""
    settings = _settings(tmp_path)
    app.dependency_overrides[get_settings] = lambda: settings
    project = await _create_project(authed_client)
    project_id = project["id"]
    node_a = await _create_node(authed_client, project_id, "Chapter A")
    await _create_node(authed_client, project_id, "Chapter B")
    base_run = await _run_full(authed_client, project_id, session_factory, file_storage, settings)

    await authed_client.patch(
        f"/api/v1/projects/{project_id}/outline/{node_a['id']}", json={"contentMarkdown": "Edited A."}
    )
    response = await authed_client.post(
        f"/api/v1/projects/{project_id}/outline", json={"title": "Chapter 0", "orderIndex": 0}
    )
    assert response.status_code in (200, 201), response.text

    text, events = await _export_markdown(authed_client, base_run["id"], session_factory, file_storage, settings)
    assert "Edited A." not in text
    assert "Fake generated content for 1." in text and "Fake generated content for 2." in text
    assert any(e["level"] == "warning" and "outline changed" in e["message"] for e in events)


async def test_export_writes_edits_in_a_nested_outline_with_a_locked_section(
    app,
    authed_client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    file_storage: InMemoryFileStorage,
    tmp_path: Path,
) -> None:
    """Parents and locked leaves come back from an import without a stored key; the export
    goes by position, valid as long as the structure is the imported one."""
    settings = _settings(tmp_path)
    app.dependency_overrides[get_settings] = lambda: settings
    project = await _create_project(authed_client)
    project_id = project["id"]
    chapter_a = await _create_node(authed_client, project_id, "Chapter A")
    section_a1 = await _create_node(authed_client, project_id, "Section A1", parentId=chapter_a["id"])
    await _create_node(authed_client, project_id, "Section A2", parentId=chapter_a["id"])
    chapter_b = await _create_node(authed_client, project_id, "Chapter B")
    base_run = await _run_full(authed_client, project_id, session_factory, file_storage, settings)

    response = await authed_client.patch(
        f"/api/v1/projects/{project_id}/outline/{chapter_b['id']}", json={"contentLocked": True}
    )
    assert response.status_code == 200, response.text
    response = await authed_client.patch(
        f"/api/v1/projects/{project_id}/outline/{section_a1['id']}",
        json={"contentMarkdown": "Edited A1.", "title": "Section A1 renamed"},
    )
    assert response.status_code == 200, response.text

    text, events = await _export_markdown(authed_client, base_run["id"], session_factory, file_storage, settings)
    assert "Edited A1." in text
    assert "Fake generated content for 1-2." in text
    assert text.count("Fake generated content for 2.") == 1
    assert not any(e["level"] == "warning" for e in events)


async def test_export_drops_the_text_of_a_section_the_user_cleared(
    app,
    authed_client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    file_storage: InMemoryFileStorage,
    tmp_path: Path,
) -> None:
    settings = _settings(tmp_path)
    app.dependency_overrides[get_settings] = lambda: settings
    project = await _create_project(authed_client)
    project_id = project["id"]
    node_a = await _create_node(authed_client, project_id, "Chapter A")
    await _create_node(authed_client, project_id, "Chapter B")
    base_run = await _run_full(authed_client, project_id, session_factory, file_storage, settings)

    response = await authed_client.patch(
        f"/api/v1/projects/{project_id}/outline/{node_a['id']}", json={"contentMarkdown": ""}
    )
    assert response.status_code == 200, response.text
    text, _ = await _export_markdown(authed_client, base_run["id"], session_factory, file_storage, settings)
    assert "Fake generated content for 1." not in text
    assert "Fake generated content for 2." in text


async def test_regenerate_resolves_previous_succeeded_run_after_a_later_run_never_succeeds(
    app,
    authed_client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    file_storage: InMemoryFileStorage,
    tmp_path: Path,
) -> None:
    """issue #66: `RunService.create` used to set `project.lastRunId` to the
    just-queued run immediately, at queue time - before it had any chance to
    succeed. `_resolvable_base_run` (regenerate/export) treats `lastRunId` as
    "the base to resume from", so a full run started after an earlier one
    succeeded, that itself never succeeds (cancelled here before the worker
    even claims it, same as a run that fails or is simply still queued),
    permanently overwrote `lastRunId` and made every subsequent
    regenerate/export 409 - even though the first run's succeeded work dir
    was still on disk and perfectly resumable."""
    settings = _settings(tmp_path)
    app.dependency_overrides[get_settings] = lambda: settings

    project = await _create_project(authed_client)
    project_id = project["id"]
    node = await _create_node(authed_client, project_id, "Chapter A")

    base_run = await _run_full(authed_client, project_id, session_factory, file_storage, settings)

    second_run_response = await authed_client.post(
        f"/api/v1/projects/{project_id}/runs", json={"outline": "project"}
    )
    assert second_run_response.status_code == 202, second_run_response.text
    second_run = second_run_response.json()

    # Queueing the second run must not overwrite `lastRunId` before it has
    # actually succeeded.
    project_after_queue = await authed_client.get(f"/api/v1/projects/{project_id}")
    assert project_after_queue.json()["lastRunId"] == base_run["id"]

    cancel_response = await authed_client.post(f"/api/v1/runs/{second_run['id']}/cancel")
    assert cancel_response.status_code == 202, cancel_response.text
    assert cancel_response.json()["status"] == "cancelled"

    project_after_cancel = await authed_client.get(f"/api/v1/projects/{project_id}")
    assert project_after_cancel.json()["lastRunId"] == base_run["id"]

    regen_response = await authed_client.post(
        f"/api/v1/projects/{project_id}/outline/{node['id']}/regenerate", json={}
    )
    assert regen_response.status_code == 202, regen_response.text
    assert regen_response.json()["baseRunId"] == base_run["id"]


async def test_regenerate_404_for_missing_node(
    app, authed_client: AsyncClient, tmp_path: Path
) -> None:
    app.dependency_overrides[get_settings] = lambda: _settings(tmp_path)
    project = await _create_project(authed_client)
    response = await authed_client.post(
        f"/api/v1/projects/{project['id']}/outline/"
        f"00000000-0000-0000-0000-000000000000/regenerate",
        json={},
    )
    assert response.status_code == 404


async def test_regenerate_409_when_no_previous_run(
    app, authed_client: AsyncClient, tmp_path: Path
) -> None:
    app.dependency_overrides[get_settings] = lambda: _settings(tmp_path)
    project = await _create_project(authed_client)
    node = await _create_node(authed_client, project["id"], "Chapter A")

    response = await authed_client.post(
        f"/api/v1/projects/{project['id']}/outline/{node['id']}/regenerate", json={}
    )
    assert response.status_code == 409


async def test_regenerate_409_when_outline_changed_since_base_run(
    app,
    authed_client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    file_storage: InMemoryFileStorage,
    tmp_path: Path,
) -> None:
    settings = _settings(tmp_path)
    app.dependency_overrides[get_settings] = lambda: settings

    project = await _create_project(authed_client)
    project_id = project["id"]
    node_a = await _create_node(authed_client, project_id, "Chapter A")
    await _run_full(authed_client, project_id, session_factory, file_storage, settings)

    # Structural edit after the base run: a new outline node.
    await _create_node(authed_client, project_id, "Chapter C (added later)")

    response = await authed_client.post(
        f"/api/v1/projects/{project_id}/outline/{node_a['id']}/regenerate", json={}
    )
    assert response.status_code == 409


async def test_regenerate_after_a_run_that_subdivided(
    app,
    authed_client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    file_storage: InMemoryFileStorage,
    tmp_path: Path,
    monkeypatch,
) -> None:
    """Issue #237: the sub-sections a run created are imported into the outline, so the
    current spec always differs from the one the engine was given. Regenerate compares
    against the outline as the import left it: accepted until a real structural edit."""
    settings = _settings(tmp_path)
    app.dependency_overrides[get_settings] = lambda: settings
    monkeypatch.setenv("FAKE_CLI_SUBDIVIDE", "1")
    monkeypatch.setattr(book_command, "ENV_ALLOWLIST", book_command.ENV_ALLOWLIST + ("FAKE_CLI_SUBDIVIDE",))

    project = await _create_project(authed_client)
    project_id = project["id"]
    node_a = await _create_node(authed_client, project_id, "Chapter A")
    await _create_node(authed_client, project_id, "Chapter B")
    await _run_full(authed_client, project_id, session_factory, file_storage, settings)

    nodes = (await authed_client.get(f"/api/v1/projects/{project_id}/outline")).json()["items"]
    parts = [n for n in nodes if n["parentId"] == node_a["id"]]
    assert len(parts) == 2  # imported sub-sections

    response = await authed_client.post(
        f"/api/v1/projects/{project_id}/outline/{parts[0]['id']}/regenerate", json={}
    )
    assert response.status_code == 202, response.text
    await _drive_generation(response.json()["id"], session_factory, file_storage, settings)

    # A summary edit changes what the engine would be given: refused as before.
    response = await authed_client.patch(
        f"/api/v1/projects/{project_id}/outline/{parts[1]['id']}", json={"summary": "Changed."}
    )
    assert response.status_code == 200, response.text
    response = await authed_client.post(
        f"/api/v1/projects/{project_id}/outline/{parts[1]['id']}/regenerate", json={}
    )
    assert response.status_code == 409
    response = await authed_client.patch(
        f"/api/v1/projects/{project_id}/outline/{parts[1]['id']}", json={"summary": ""}
    )
    assert response.status_code == 200, response.text
    response = await authed_client.post(
        f"/api/v1/projects/{project_id}/outline/{parts[1]['id']}/regenerate", json={}
    )
    assert response.status_code == 202, response.text
    await _drive_generation(response.json()["id"], session_factory, file_storage, settings)

    await _create_node(authed_client, project_id, "Chapter C (added later)")
    response = await authed_client.post(
        f"/api/v1/projects/{project_id}/outline/{parts[1]['id']}/regenerate", json={}
    )
    assert response.status_code == 409


async def test_regenerate_without_a_recorded_import_falls_back_to_the_input_hash(
    app,
    authed_client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    file_storage: InMemoryFileStorage,
    tmp_path: Path,
    monkeypatch,
) -> None:
    """A work directory from before #237 has no `imported_spec.sha256`: the check uses the
    spec the engine was given, so the imported sub-sections still count as drift."""
    settings = _settings(tmp_path)
    app.dependency_overrides[get_settings] = lambda: settings
    monkeypatch.setenv("FAKE_CLI_SUBDIVIDE", "1")
    monkeypatch.setattr(book_command, "ENV_ALLOWLIST", book_command.ENV_ALLOWLIST + ("FAKE_CLI_SUBDIVIDE",))

    project = await _create_project(authed_client)
    project_id = project["id"]
    node_a = await _create_node(authed_client, project_id, "Chapter A")
    await _run_full(authed_client, project_id, session_factory, file_storage, settings)
    work_dirs = list(Path(tmp_path).rglob(book_command.IMPORTED_SPEC_FILENAME))
    assert len(work_dirs) == 1, work_dirs
    work_dirs[0].unlink()

    nodes = (await authed_client.get(f"/api/v1/projects/{project_id}/outline")).json()["items"]
    part = next(n for n in nodes if n["parentId"] == node_a["id"])
    response = await authed_client.post(
        f"/api/v1/projects/{project_id}/outline/{part['id']}/regenerate", json={}
    )
    assert response.status_code == 409


async def test_regenerate_succeeds_for_an_untouched_generate_mode_node(
    app,
    authed_client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    file_storage: InMemoryFileStorage,
    tmp_path: Path,
) -> None:
    """Baseline for the drift check below: a `generate`-mode base run whose
    outline hasn't changed since must still regenerate normally - the
    node's `cli_key` as persisted at import time should match what the
    outline's (unchanged) current shape recomputes for it."""
    settings = _settings(tmp_path)
    app.dependency_overrides[get_settings] = lambda: settings

    project = await _create_project(authed_client)
    project_id = project["id"]

    response = await authed_client.post(
        f"/api/v1/projects/{project_id}/runs", json={"outline": "generate"}
    )
    assert response.status_code == 202, response.text
    finished = await _drive_generation(
        response.json()["id"], session_factory, file_storage, settings
    )
    assert finished.status.value == "succeeded", finished.error

    outline_response = await authed_client.get(f"/api/v1/projects/{project_id}/outline")
    nodes = outline_response.json()["items"]
    target = next(n for n in nodes if n["title"] == "Chapter One")
    assert target["cliKey"] == "1"

    response = await authed_client.post(
        f"/api/v1/projects/{project_id}/outline/{target['id']}/regenerate", json={}
    )
    assert response.status_code == 202, response.text


async def test_regenerate_409_when_outline_changed_since_a_generate_mode_base_run(
    app,
    authed_client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    file_storage: InMemoryFileStorage,
    tmp_path: Path,
) -> None:
    """Regression for issue #58: a base run created with `outline:
    "generate"` renders a spec TXT with no outline in it at all
    (`SpecRenderer.render(..., include_outline=False)`), so the
    project-mode drift check (hashing that TXT) can never detect a
    structural edit for it - `cli_key` is positional, so inserting a node
    ahead of the target shifts which CLI section `_prepare_regenerate`
    would delete/regenerate and `import_single_node` would write back onto
    it, silently touching the wrong outline row. `RunService.
    regenerate_node` should instead compare the target node's `cli_key` as
    persisted at import time against what the outline's *current* shape
    recomputes for it."""
    settings = _settings(tmp_path)
    app.dependency_overrides[get_settings] = lambda: settings

    project = await _create_project(authed_client)
    project_id = project["id"]

    response = await authed_client.post(
        f"/api/v1/projects/{project_id}/runs", json={"outline": "generate"}
    )
    assert response.status_code == 202, response.text
    finished = await _drive_generation(
        response.json()["id"], session_factory, file_storage, settings
    )
    assert finished.status.value == "succeeded", finished.error

    outline_response = await authed_client.get(f"/api/v1/projects/{project_id}/outline")
    nodes = outline_response.json()["items"]
    target = next(n for n in nodes if n["title"] == "Chapter One")
    assert target["cliKey"] == "1"

    # Structural edit after the base run: insert a new node ahead of the
    # target, shifting its recomputed `cliKey` - the TXT's outline section
    # doesn't exist in generate mode, so nothing about this edit is visible
    # to the project-mode hash check.
    await _create_node(authed_client, project_id, "Inserted First", orderIndex=0)

    response = await authed_client.post(
        f"/api/v1/projects/{project_id}/outline/{target['id']}/regenerate", json={}
    )
    assert response.status_code == 409


async def test_regenerate_409_when_project_has_an_active_run(
    app,
    authed_client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    file_storage: InMemoryFileStorage,
    tmp_path: Path,
) -> None:
    settings = _settings(tmp_path)
    app.dependency_overrides[get_settings] = lambda: settings

    project = await _create_project(authed_client)
    project_id = project["id"]
    node = await _create_node(authed_client, project_id, "Chapter A")
    await _run_full(authed_client, project_id, session_factory, file_storage, settings)

    # A second run left queued (never driven) is still "active".
    await authed_client.post(f"/api/v1/projects/{project_id}/runs", json={"outline": "project"})

    response = await authed_client.post(
        f"/api/v1/projects/{project_id}/outline/{node['id']}/regenerate", json={}
    )
    assert response.status_code == 409


async def test_export_409_when_base_run_not_succeeded(
    app, authed_client: AsyncClient, tmp_path: Path
) -> None:
    app.dependency_overrides[get_settings] = lambda: _settings(tmp_path)
    project = await _create_project(authed_client)
    run_response = await authed_client.post(
        f"/api/v1/projects/{project['id']}/runs", json={"outline": "project"}
    )
    run = run_response.json()  # left "queued" - never driven.

    response = await authed_client.post(f"/api/v1/runs/{run['id']}/exports", json={"format": "pdf"})
    assert response.status_code == 409


async def test_export_404_for_missing_run(app, authed_client: AsyncClient, tmp_path: Path) -> None:
    app.dependency_overrides[get_settings] = lambda: _settings(tmp_path)
    response = await authed_client.post(
        "/api/v1/runs/00000000-0000-0000-0000-000000000000/exports",
        json={"format": "latex"},
    )
    assert response.status_code == 404


async def test_regenerate_reverts_node_status_when_the_run_fails(
    app,
    authed_client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    file_storage: InMemoryFileStorage,
    tmp_path: Path,
) -> None:
    settings = _settings(tmp_path)
    app.dependency_overrides[get_settings] = lambda: settings

    project = await _create_project(authed_client)
    project_id = project["id"]
    node = await _create_node(authed_client, project_id, "Chapter A")
    base_run = await _run_full(authed_client, project_id, session_factory, file_storage, settings)

    node_before = await _get_node(authed_client, project_id, node["id"])
    assert node_before["status"] == "compiled"

    regen_response = await authed_client.post(
        f"/api/v1/projects/{project_id}/outline/{node['id']}/regenerate", json={}
    )
    regen_run = regen_response.json()

    node_drafting = await _get_node(authed_client, project_id, node["id"])
    assert node_drafting["status"] == "drafting"

    # Sabotage the work directory the regenerate run was meant to reuse, so
    # `GenerationService._prepare_regenerate` fails before the CLI even
    # runs.
    shutil.rmtree(Path(settings.runs_dir) / base_run["id"])

    finished = await _drive_generation(regen_run["id"], session_factory, file_storage, settings)
    assert finished.status.value == "failed"

    node_after = await _get_node(authed_client, project_id, node["id"])
    assert node_after["status"] == "compiled"


async def test_regenerate_failure_after_prepare_restores_the_base_work_dir(
    app,
    authed_client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    file_storage: InMemoryFileStorage,
    tmp_path: Path,
) -> None:
    """Regression for issue #58: `_prepare_regenerate` deletes the target
    section's Markdown (keeping a backup) and appends a "Writing
    instructions:" trailer to the node's summary in `structure_graph.json`
    *before* the CLI ever runs. If the CLI subprocess itself then fails
    (unlike `test_regenerate_reverts_node_status_when_the_run_fails`, whose
    failure happens *before* `_prepare_regenerate` gets to mutate anything),
    both of those mutations used to be permanent: the base work dir lost
    the section forever and carried the leftover modifier into every later
    `export`/`regenerate` on the same work dir. They should now be rolled
    back."""
    settings = _settings(tmp_path)
    app.dependency_overrides[get_settings] = lambda: settings

    project = await _create_project(authed_client)
    project_id = project["id"]
    node = await _create_node(authed_client, project_id, "Chapter A")
    base_run = await _run_full(authed_client, project_id, session_factory, file_storage, settings)

    node_before = await _get_node(authed_client, project_id, node["id"])
    cli_key = node_before["cliKey"]
    work_dir = Path(settings.runs_dir) / base_run["id"]
    out_dir = work_dir / "out"
    graph_before = (out_dir / "structure_graph.json").read_text(encoding="utf-8")
    section_before = (out_dir / "sections" / f"{cli_key}.md").read_text(encoding="utf-8")

    regen_response = await authed_client.post(
        f"/api/v1/projects/{project_id}/outline/{node['id']}/regenerate",
        json={"promptModifier": "add worked examples"},
    )
    assert regen_response.status_code == 202, regen_response.text
    regen_run = regen_response.json()

    # Points the CLI subprocess at a script that doesn't exist, so it exits
    # non-zero *after* `_prepare_regenerate` has already run (unlike
    # `test_regenerate_reverts_node_status_when_the_run_fails`, which
    # sabotages the work dir itself before `_prepare_regenerate` even gets
    # a chance to touch it).
    broken_settings = _settings(tmp_path, cli_entrypoint=str(tmp_path / "does_not_exist.py"))
    finished = await _drive_generation(
        regen_run["id"], session_factory, file_storage, broken_settings
    )
    assert finished.status.value == "failed"

    # The base work dir must be exactly as it was before the regenerate
    # attempt touched it.
    assert (out_dir / "structure_graph.json").read_text(encoding="utf-8") == graph_before
    assert (out_dir / "sections" / f"{cli_key}.md").read_text(encoding="utf-8") == section_before
    assert not (out_dir / "regen_history" / "structure_graph.json.prev").exists()
    assert not (out_dir / "regen_history" / f"{cli_key}.md.prev").exists()

    node_after = await _get_node(authed_client, project_id, node["id"])
    assert node_after["status"] == "compiled"
    assert node_after["contentMarkdown"] == node_before["contentMarkdown"]

    # A later export from the same base run should just rebuild TeX/PDF -
    # not silently regenerate the section the failed attempt deleted, with
    # a modifier the user's regenerate request never actually completed.
    export_response = await authed_client.post(
        f"/api/v1/runs/{base_run['id']}/exports", json={"format": "pdf"}
    )
    assert export_response.status_code == 202, export_response.text
    export_run = export_response.json()
    export_finished = await _drive_generation(
        export_run["id"], session_factory, file_storage, settings
    )
    assert export_finished.status.value == "succeeded", export_finished.error

    events_response = await authed_client.get(f"/api/v1/runs/{export_run['id']}/events?limit=1000")
    section_events = [e for e in events_response.json()["items"] if e["stage"] == "section"]
    assert section_events == []


async def test_regenerate_does_not_stack_writing_instructions_across_attempts(
    app,
    authed_client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    file_storage: InMemoryFileStorage,
    tmp_path: Path,
) -> None:
    """Regression for issue #58: every regenerate on the same node used to
    append another "Writing instructions: ..." line to the graph's copy of
    the node's summary without ever stripping the previous one, so a
    second regenerate's fabricated content (`fake_cli.py` echoes the node
    summary into the generated section) would carry *both* modifiers
    stacked together."""
    settings = _settings(tmp_path)
    app.dependency_overrides[get_settings] = lambda: settings

    project = await _create_project(authed_client)
    project_id = project["id"]
    node = await _create_node(authed_client, project_id, "Chapter A")
    await _run_full(authed_client, project_id, session_factory, file_storage, settings)

    first = await authed_client.post(
        f"/api/v1/projects/{project_id}/outline/{node['id']}/regenerate",
        json={"promptModifier": "first modifier"},
    )
    assert first.status_code == 202, first.text
    finished_first = await _drive_generation(
        first.json()["id"], session_factory, file_storage, settings
    )
    assert finished_first.status.value == "succeeded", finished_first.error

    second = await authed_client.post(
        f"/api/v1/projects/{project_id}/outline/{node['id']}/regenerate",
        json={"promptModifier": "second modifier"},
    )
    assert second.status_code == 202, second.text
    finished_second = await _drive_generation(
        second.json()["id"], session_factory, file_storage, settings
    )
    assert finished_second.status.value == "succeeded", finished_second.error

    node_after = await _get_node(authed_client, project_id, node["id"])
    assert "Writing instructions: second modifier" in node_after["contentMarkdown"]
    assert "first modifier" not in node_after["contentMarkdown"]


async def test_cancelling_a_queued_regenerate_run_reverts_the_node_status(
    app,
    authed_client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    file_storage: InMemoryFileStorage,
    tmp_path: Path,
) -> None:
    """issue #63: `regenerate_node` flips the target node to `drafting`
    immediately, before the worker ever claims the run - if the run is
    cancelled while still `queued`, the worker's own `_revert_node_status`
    never gets a chance to run, and the node stayed at `drafting` forever."""
    settings = _settings(tmp_path)
    app.dependency_overrides[get_settings] = lambda: settings

    project = await _create_project(authed_client)
    project_id = project["id"]
    node = await _create_node(authed_client, project_id, "Chapter A")
    await _run_full(authed_client, project_id, session_factory, file_storage, settings)

    node_before = await _get_node(authed_client, project_id, node["id"])
    assert node_before["status"] == "compiled"

    regen_response = await authed_client.post(
        f"/api/v1/projects/{project_id}/outline/{node['id']}/regenerate", json={}
    )
    regen_run = regen_response.json()

    node_drafting = await _get_node(authed_client, project_id, node["id"])
    assert node_drafting["status"] == "drafting"

    cancel_response = await authed_client.post(f"/api/v1/runs/{regen_run['id']}/cancel")
    assert cancel_response.status_code == 202
    assert cancel_response.json()["status"] == "cancelled"

    node_after = await _get_node(authed_client, project_id, node["id"])
    assert node_after["status"] == "compiled"

    events_response = await authed_client.get(f"/api/v1/runs/{regen_run['id']}/events")
    assert events_response.json()["total"] == 1
    assert events_response.json()["items"][0]["stage"] == "done"


async def test_regenerate_409_for_a_non_leaf_node(
    app,
    authed_client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    file_storage: InMemoryFileStorage,
    tmp_path: Path,
) -> None:
    """issue #77: the CLI only ever writes `sections/<key>.md` for leaves,
    so regenerating a parent node would run a full CLI invocation,
    `--resume` every leaf, "succeed", import nothing, and leave the node
    stuck at `drafting` forever. Reject it outright instead."""
    settings = _settings(tmp_path)
    app.dependency_overrides[get_settings] = lambda: settings

    project = await _create_project(authed_client)
    project_id = project["id"]
    parent = await _create_node(authed_client, project_id, "Chapter A")
    await _create_node(authed_client, project_id, "Section A.1", parentId=parent["id"])

    await _run_full(authed_client, project_id, session_factory, file_storage, settings)

    parent_before = await _get_node(authed_client, project_id, parent["id"])
    assert parent_before["status"] == "not_started"

    response = await authed_client.post(
        f"/api/v1/projects/{project_id}/outline/{parent['id']}/regenerate", json={}
    )
    assert response.status_code == 409

    parent_after = await _get_node(authed_client, project_id, parent["id"])
    assert parent_after["status"] == "not_started"


async def test_regenerate_reverts_node_status_when_the_run_imports_no_content_change(
    app,
    authed_client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    file_storage: InMemoryFileStorage,
    tmp_path: Path,
) -> None:
    """Backstop half of issue #77's fix, exercised at the
    `GenerationService`/`import_single_node` layer directly (bypassing
    `RunService.regenerate_node`'s new 409, which already covers this for
    runs created through the API) - a `regenerate_section` run that
    "succeeds" without actually importing any content change must not
    leave its target node stuck at `drafting`."""
    settings = _settings(tmp_path)
    app.dependency_overrides[get_settings] = lambda: settings

    project = await _create_project(authed_client)
    project_id = project["id"]
    parent = await _create_node(authed_client, project_id, "Chapter A")
    await _create_node(authed_client, project_id, "Section A.1", parentId=parent["id"])

    base_run = await _run_full(authed_client, project_id, session_factory, file_storage, settings)

    parent_before = await _get_node(authed_client, project_id, parent["id"])
    assert parent_before["status"] == "not_started"

    now = datetime.now(timezone.utc)
    async with session_factory() as session:
        base = await SqlAlchemyRunRepository(session).get(uuid.UUID(base_run["id"]))
        assert base is not None
        run = Run(
            id=uuid.uuid4(),
            project_id=uuid.UUID(project_id),
            kind=RunKind.regenerate_section,
            status=RunStatus.queued,
            options=dataclass_replace(base.options, resume=True),
            base_run_id=base.id,
            target_node_id=uuid.UUID(parent["id"]),
            target_node_previous_status=NodeStatus.NOT_STARTED,
            work_dir=base.work_dir,
            exit_code=None,
            error=None,
            cancel_requested=False,
            locked_by=None,
            heartbeat_at=None,
            queued_at=now,
            started_at=None,
            finished_at=None,
            total_tokens=None,
            total_cost_usd=None,
        )
        await SqlAlchemyRunRepository(session).add(run)

    finished = await _drive_generation(str(run.id), session_factory, file_storage, settings)
    assert finished.status.value == "succeeded", finished.error

    parent_after = await _get_node(authed_client, project_id, parent["id"])
    assert parent_after["status"] == "not_started"

    project_after = await authed_client.get(f"/api/v1/projects/{project_id}")
    assert project_after.json()["lastRunId"] == base_run["id"]


async def test_an_export_of_a_project_with_the_statement_on_gets_its_facts(
    app,
    authed_client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    file_storage: InMemoryFileStorage,
    tmp_path: Path,
) -> None:
    """Issue #384: the export's work directory holds `ai_use.json` (what the CLI's `--ai-use`
    reads) from the project's record; a full run never keeps one."""
    import json

    from api.infrastructure.cli import book_command

    settings = _settings(tmp_path)
    app.dependency_overrides[get_settings] = lambda: settings
    project_id = (await _create_project(authed_client))["id"]
    node = await _create_node(authed_client, project_id, "Chapter A")
    base_run = await _run_full(authed_client, project_id, session_factory, file_storage, settings)
    await authed_client.patch(f"/api/v1/projects/{project_id}/outline/{node['id']}", json={"contentMarkdown": "Edited."})
    assert (await authed_client.patch(f"/api/v1/projects/{project_id}", json={"aiStatement": True})).status_code == 200

    response = await authed_client.post(f"/api/v1/runs/{base_run['id']}/exports", json={"format": "pdf"})
    assert response.status_code == 202, response.text
    finished = await _drive_generation(response.json()["id"], session_factory, file_storage, settings, provenance=True)
    assert finished.status.value == "succeeded", finished.error
    assert finished.options.ai_statement is True
    facts = json.loads((Path(finished.work_dir) / book_command.AI_USE_FILENAME).read_text(encoding="utf-8"))
    assert facts["sections"] >= 1 and facts["edited"] == 1 and facts["editors"]


async def _claim_prepare_and_release(
    run_id: str, session_factory: async_sessionmaker[AsyncSession], storage, settings: Settings,
    *, cancel_first: bool = False, lease_lost: bool = False,
) -> Run:
    """A worker claims the regenerate run, gets through its preparation (the target section
    deleted, the graph's prompt-modifier trailer written, the backups taken) and hands it back to
    the queue, as a worker shutting down mid-preparation does (#322)."""
    async with session_factory() as session:
        queue = SqlAlchemyRunQueue(session)
        run = await queue.claim("test-worker")
        assert run is not None and str(run.id) == run_id
        service = GenerationService(
            run_repository=SqlAlchemyRunRepository(session),
            run_event_repository=SqlAlchemyRunEventRepository(session),
            run_queue=queue,
            project_repository=SqlAlchemyProjectRepository(session),
            outline_repository=SqlAlchemyOutlineRepository(session),
            source_repository=SqlAlchemySourceRepository(session),
            file_repository=SqlAlchemyFileRepository(session),
            file_storage=storage,
            run_artifact_repository=SqlAlchemyRunArtifactRepository(session),
            settings=settings,
            worker_id="test-worker",
        )
        await service._prepare_regenerate(run)
        if cancel_first:
            # The user cancels while the worker holds the run (only the flag is set), then the
            # worker stops: its hand-back ends the run cancelled instead of requeuing it.
            async with session_factory() as api_session:
                await SqlAlchemyRunRepository(api_session).request_cancel(run.id)
                if lease_lost:  # ... unless the stale sweep gave the run to another worker meanwhile
                    await api_session.execute(
                        sa_update(RunRecord).where(RunRecord.id == run.id).values(locked_by="worker-2")
                    )
                    await api_session.commit()
            return await service._release_for_shutdown(run)
        assert await queue.release(run.id, "test-worker")
        return run


async def test_a_regenerate_run_released_mid_preparation_and_cancelled_while_queued_restores_the_work_dir(
    app,
    authed_client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    file_storage: InMemoryFileStorage,
    tmp_path: Path,
) -> None:
    """Issue #324: the run's preparation deleted the target section and wrote the prompt-modifier
    trailer into the graph (keeping backups); a worker shutdown released it back to `queued`; the
    user cancelled it there. The API's `queued -> cancelled` transition reverted only the node's
    status: the base work dir kept no section, the trailer and the orphaned backups. It rolls the
    backups back the way the worker's own end of a run does."""
    settings = _settings(tmp_path)
    app.dependency_overrides[get_settings] = lambda: settings
    project = await _create_project(authed_client)
    project_id = project["id"]
    node = await _create_node(authed_client, project_id, "Chapter A")
    base_run = await _run_full(authed_client, project_id, session_factory, file_storage, settings)
    cli_key = (await _get_node(authed_client, project_id, node["id"]))["cliKey"]
    out_dir = Path(settings.runs_dir) / base_run["id"] / "out"
    graph_before = (out_dir / "structure_graph.json").read_text(encoding="utf-8")
    section_before = (out_dir / "sections" / f"{cli_key}.md").read_text(encoding="utf-8")

    regen = await authed_client.post(
        f"/api/v1/projects/{project_id}/outline/{node['id']}/regenerate",
        json={"promptModifier": "add worked examples"},
    )
    assert regen.status_code == 202, regen.text
    run_id = regen.json()["id"]
    await _claim_prepare_and_release(run_id, session_factory, file_storage, settings)
    assert not (out_dir / "sections" / f"{cli_key}.md").exists()  # what preparation did
    assert "add worked examples" in (out_dir / "structure_graph.json").read_text(encoding="utf-8")

    cancelled = await authed_client.post(f"/api/v1/runs/{run_id}/cancel")
    assert cancelled.status_code == 202, cancelled.text
    assert cancelled.json()["status"] == "cancelled"

    assert (out_dir / "sections" / f"{cli_key}.md").read_text(encoding="utf-8") == section_before
    assert (out_dir / "structure_graph.json").read_text(encoding="utf-8") == graph_before
    assert not list((out_dir / "regen_history").glob("*"))
    node_after = await _get_node(authed_client, project_id, node["id"])
    assert node_after["status"] == "compiled"
    events = (await authed_client.get(f"/api/v1/runs/{run_id}/events?limit=100")).json()["items"]
    assert [e["stage"] for e in events].count("done") == 1
    assert cancelled.json()["startedAt"] is None  # ended as a queued run, never started
    # The section is editable again and a new regenerate is admitted.
    again = await authed_client.post(f"/api/v1/projects/{project_id}/outline/{node['id']}/regenerate", json={})
    assert again.status_code == 202, again.text


async def test_a_regenerate_run_cancelled_while_running_and_then_handed_back_ends_cancelled(
    app,
    authed_client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    file_storage: InMemoryFileStorage,
    tmp_path: Path,
) -> None:
    """The other order of #324's race: the cancel lands while a worker holds the run (it sets
    only `cancel_requested`), then the worker shuts down. The run is not handed back to wait,
    shown `queued`, for a claim to end it: it ends cancelled at once, its work dir rolled back."""
    settings = _settings(tmp_path)
    app.dependency_overrides[get_settings] = lambda: settings
    project = await _create_project(authed_client)
    project_id = project["id"]
    node = await _create_node(authed_client, project_id, "Chapter A")
    base_run = await _run_full(authed_client, project_id, session_factory, file_storage, settings)
    cli_key = (await _get_node(authed_client, project_id, node["id"]))["cliKey"]
    out_dir = Path(settings.runs_dir) / base_run["id"] / "out"
    graph_before = (out_dir / "structure_graph.json").read_text(encoding="utf-8")
    section_before = (out_dir / "sections" / f"{cli_key}.md").read_text(encoding="utf-8")
    regen = await authed_client.post(
        f"/api/v1/projects/{project_id}/outline/{node['id']}/regenerate", json={"promptModifier": "add examples"}
    )
    ended = await _claim_prepare_and_release(
        regen.json()["id"], session_factory, file_storage, settings, cancel_first=True
    )
    assert ended.status == RunStatus.cancelled
    assert (out_dir / "sections" / f"{cli_key}.md").read_text(encoding="utf-8") == section_before
    assert (out_dir / "structure_graph.json").read_text(encoding="utf-8") == graph_before
    assert (await _get_node(authed_client, project_id, node["id"]))["status"] == "compiled"
    events = (await authed_client.get(f"/api/v1/runs/{regen.json()['id']}/events?limit=100")).json()["items"]
    assert [e["stage"] for e in events].count("done") == 1 and events[-1]["stage"] == "done"


async def test_a_cancel_waits_for_the_lane_before_a_released_regenerate_is_rolled_back(
    app,
    authed_client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    file_storage: InMemoryFileStorage,
    tmp_path: Path,
) -> None:
    """The rollback touches the base work dir the project's exports and other regenerates share,
    so it happens only while the run holds the project's lane. With another run of the project
    running, the API records the cancel and leaves the files alone; the claim that next takes the
    lane ends the run and rolls it back."""
    settings = _settings(tmp_path)
    app.dependency_overrides[get_settings] = lambda: settings
    project = await _create_project(authed_client)
    project_id = project["id"]
    node = await _create_node(authed_client, project_id, "Chapter A")
    base_run = await _run_full(authed_client, project_id, session_factory, file_storage, settings)
    cli_key = (await _get_node(authed_client, project_id, node["id"]))["cliKey"]
    out_dir = Path(settings.runs_dir) / base_run["id"] / "out"
    section_before = (out_dir / "sections" / f"{cli_key}.md").read_text(encoding="utf-8")
    regen = await authed_client.post(
        f"/api/v1/projects/{project_id}/outline/{node['id']}/regenerate", json={"promptModifier": "add examples"}
    )
    run_id = regen.json()["id"]
    await _claim_prepare_and_release(run_id, session_factory, file_storage, settings)
    async with session_factory() as session:  # another run of the project holds the lane
        repo = SqlAlchemyRunRepository(session)
        base = await repo.get(uuid.UUID(base_run["id"]))
        assert base is not None
        other = await repo.add(dataclass_replace(
            base, id=uuid.uuid4(), kind=RunKind.export, status=RunStatus.running, locked_by="worker-9",
            started_at=datetime.now(timezone.utc), heartbeat_at=datetime.now(timezone.utc), finished_at=None,
        ))

    cancelled = await authed_client.post(f"/api/v1/runs/{run_id}/cancel")
    assert cancelled.status_code == 202, cancelled.text
    assert cancelled.json()["status"] == "queued"  # ended by the next claim of the lane
    async with session_factory() as session:
        flagged = await SqlAlchemyRunRepository(session).get(uuid.UUID(run_id))
    assert flagged is not None and flagged.cancel_requested
    assert not (out_dir / "sections" / f"{cli_key}.md").exists()  # not touched while the lane is taken

    async with session_factory() as session:
        repo = SqlAlchemyRunRepository(session)
        held = await repo.get(other.id)
        assert held is not None
        await repo.finalize(dataclass_replace(held, status=RunStatus.succeeded, finished_at=datetime.now(timezone.utc)))
    ended = await _drive_generation(run_id, session_factory, file_storage, settings)
    assert ended.status == RunStatus.cancelled
    assert (out_dir / "sections" / f"{cli_key}.md").read_text(encoding="utf-8") == section_before
    assert (await _get_node(authed_client, project_id, node["id"]))["status"] == "compiled"
    events = (await authed_client.get(f"/api/v1/runs/{run_id}/events?limit=100")).json()["items"]
    assert [e["stage"] for e in events].count("done") == 1


async def test_a_worker_that_lost_the_run_does_not_end_it_at_shutdown(
    app,
    authed_client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    file_storage: InMemoryFileStorage,
    tmp_path: Path,
) -> None:
    """A cancelled run the stale sweep gave another worker is that worker's to end: the old one,
    shutting down, neither ends it nor rolls back the work dir the new owner uses."""
    settings = _settings(tmp_path)
    app.dependency_overrides[get_settings] = lambda: settings
    project = await _create_project(authed_client)
    project_id = project["id"]
    node = await _create_node(authed_client, project_id, "Chapter A")
    base_run = await _run_full(authed_client, project_id, session_factory, file_storage, settings)
    cli_key = (await _get_node(authed_client, project_id, node["id"]))["cliKey"]
    out_dir = Path(settings.runs_dir) / base_run["id"] / "out"
    regen = await authed_client.post(f"/api/v1/projects/{project_id}/outline/{node['id']}/regenerate", json={})
    left = await _claim_prepare_and_release(
        regen.json()["id"], session_factory, file_storage, settings, cancel_first=True, lease_lost=True
    )
    assert left.status == RunStatus.running and left.locked_by == "worker-2"
    assert not (out_dir / "sections" / f"{cli_key}.md").exists()  # the new owner's to roll back
    assert (out_dir / "regen_history" / "owner").read_text(encoding="utf-8").strip() == regen.json()["id"]
