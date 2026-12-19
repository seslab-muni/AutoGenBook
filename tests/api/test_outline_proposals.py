"""Outline proposals: `plan` runs and their drafts (issue #185)."""

from __future__ import annotations

import uuid
from dataclasses import replace
from pathlib import Path

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from api.domain.models import RunKind, RunOptions, RunStatus
from api.infrastructure.db.repositories import SqlAlchemyProjectRepository
from api.infrastructure.db.run_repository import SqlAlchemyRunRepository
from api.infrastructure.storage.memory import InMemoryFileStorage
from tests.api.test_generation_service import _make_run, _make_service, _settings


async def _project(client: AsyncClient, **overrides) -> str:
    response = await client.post("/api/v1/projects", json={"title": "Services", "topic": "Service science", **overrides})
    assert response.status_code == 201, response.text
    return response.json()["id"]


async def test_a_proposal_is_a_plan_run_that_replaces_the_unfinished_one(authed_client: AsyncClient) -> None:
    project_id = await _project(authed_client)
    url = f"/api/v1/projects/{project_id}/outline/proposals"
    first = await authed_client.post(url, json={"hint": "Week 1: Basics"})
    assert first.status_code == 202, first.text
    assert first.json()["kind"] == "plan"
    second = await authed_client.post(url, json={})
    assert second.status_code == 202
    assert (await authed_client.get(f"/api/v1/runs/{first.json()['id']}")).json()["status"] == "cancelled"

    # Writing the outline stays possible while a proposal is being made.
    created = await authed_client.post(f"/api/v1/projects/{project_id}/outline", json={"title": "Mine"})
    assert created.status_code == 201


async def test_no_proposal_while_a_book_run_is_active(authed_client: AsyncClient) -> None:
    project_id = await _project(authed_client)
    assert (await authed_client.post(f"/api/v1/projects/{project_id}/runs", json={"outline": "generate"})).status_code == 202
    response = await authed_client.post(f"/api/v1/projects/{project_id}/outline/proposals", json={})
    assert response.status_code == 409


async def test_a_branch_proposal_needs_a_node_of_the_project(authed_client: AsyncClient) -> None:
    project_id = await _project(authed_client)
    response = await authed_client.post(
        f"/api/v1/projects/{project_id}/outline/proposals", json={"nodeId": str(uuid.uuid4())}
    )
    assert response.status_code == 404


async def _execute_plan(
    session_factory: async_sessionmaker[AsyncSession], tmp_path: Path, project_id: str, **options
) -> str:
    async with session_factory() as session:
        project = await SqlAlchemyProjectRepository(session).get(uuid.UUID(project_id))
        assert project is not None
        run = _make_run(
            project.id,
            tmp_path / "plan",
            kind=RunKind.plan,
            options=RunOptions(outline="generate", output_format="markdown", plan_only=True, **options),
        )
        if options.get("plan_node_key"):
            run = replace(run, options=replace(run.options, outline="project"))
        run = await SqlAlchemyRunRepository(session).add(run)
        finished = await _make_service(session, InMemoryFileStorage(), _settings(runs_dir=str(tmp_path))).execute(run)
    assert finished.status == RunStatus.succeeded, finished.error
    return str(run.id)


async def test_a_finished_proposal_is_a_draft_diffed_against_the_outline(
    authed_client: AsyncClient, session_factory: async_sessionmaker[AsyncSession], tmp_path: Path
) -> None:
    project_id = await _project(authed_client)
    await authed_client.put(f"/api/v1/projects/{project_id}/outline", json=[{"title": "Old chapter"}])
    run_id = await _execute_plan(session_factory, tmp_path, project_id, plan_hint="Week 1: Origins")

    response = await authed_client.get(f"/api/v1/projects/{project_id}/outline/proposals/{run_id}")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "succeeded"
    titles = [(n["title"], n["state"]) for n in body["nodes"]]
    assert ("Week 1: Origins", "added") in titles  # built on the author's draft
    assert ("Old chapter", "removed") in titles
    assert all(len(n["children"]) == 2 for n in body["nodes"] if n["state"] == "added")
    assert response.headers["ETag"]
    # The proposal wrote nothing.
    assert [n["title"] for n in (await authed_client.get(f"/api/v1/projects/{project_id}/outline")).json()["items"]] == ["Old chapter"]


async def test_a_branch_proposal_changes_only_that_branch(
    authed_client: AsyncClient, session_factory: async_sessionmaker[AsyncSession], tmp_path: Path
) -> None:
    project_id = await _project(authed_client)
    await authed_client.put(
        f"/api/v1/projects/{project_id}/outline",
        json=[{"title": "A", "children": [{"title": "A1"}]}, {"title": "B"}],
    )
    run_id = await _execute_plan(session_factory, tmp_path, project_id, plan_node_key="2")
    body = (await authed_client.get(f"/api/v1/projects/{project_id}/outline/proposals/{run_id}")).json()
    a, b = body["nodes"]
    assert (a["state"], [c["state"] for c in a["children"]]) == ("matched", ["matched"])
    assert b["state"] == "matched" and [c["state"] for c in b["children"]] == ["added", "added"]


async def test_a_proposal_of_another_project_or_kind_is_not_found(authed_client: AsyncClient) -> None:
    project_id = await _project(authed_client)
    other = await _project(authed_client)
    run = (await authed_client.post(f"/api/v1/projects/{other}/outline/proposals", json={})).json()
    assert (await authed_client.get(f"/api/v1/projects/{project_id}/outline/proposals/{run['id']}")).status_code == 404
    full = (await authed_client.post(f"/api/v1/projects/{project_id}/runs", json={"outline": "generate"})).json()
    assert (await authed_client.get(f"/api/v1/projects/{project_id}/outline/proposals/{full['id']}")).status_code == 404
