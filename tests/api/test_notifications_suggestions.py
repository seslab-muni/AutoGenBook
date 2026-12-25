"""In-app notifications (issue #383): a copilot suggestion someone asked for, once ready, tells
the section's writers who may accept it - and only while it waits."""

from __future__ import annotations

import pytest_asyncio
from httpx import AsyncClient

from api.application.revisions import RevisionRunner
from api.domain.models import User
from fake_llm import FakeLLM
from tests.api.conftest import share

PROJECT = {"title": "Kvantové kódy", "subtitle": "S", "authors": ["Ada"], "topic": "stabilizer codes"}
BODY = (
    "Stabilizer codes protect quantum information.\n\n"
    "The generators of S must pairwise commute, otherwise the group contains minus identity.\n"
)


@pytest_asyncio.fixture
async def session_factory(isolated_session_factory):
    """Own connection per session: the revision job runs next to requests."""
    yield isolated_session_factory


async def _suggest(client: AsyncClient, runner: RevisionRunner, project_id: str, node_id: str) -> str:
    response = await client.post(
        f"/api/v1/projects/{project_id}/outline/{node_id}/revisions", json={"instruction": "Add a short proof."}
    )
    assert response.status_code == 202, response.text
    await runner.wait_idle(20)
    return response.json()["suggestion"]["id"]


async def _kinds(client: AsyncClient) -> list[tuple[str, str | None]]:
    return [(i["kind"], i["actorName"]) for i in (await client.get("/api/v1/notifications")).json()["items"]]


async def test_a_ready_suggestion_tells_the_writers_who_may_accept_it(
    authed_client: AsyncClient,
    revision_runner: RevisionRunner,
    fake_llm: FakeLLM,
    session_factory,
    seeded_user: User,
    client_for,
) -> None:
    project_id = (await authed_client.post("/api/v1/projects", json=PROJECT)).json()["id"]
    node_id = (await authed_client.post(f"/api/v1/projects/{project_id}/outline", json={"title": "Stabilizátory"})).json()["id"]
    editor, editor_user = await client_for("editor@example.com", "Editorka")
    reviewer, reviewer_user = await client_for("reviewer@example.com", "Recenzent")
    await share(session_factory, project_id, editor_user, "editor")
    await share(session_factory, project_id, reviewer_user, "reviewer")
    saved = await editor.patch(f"/api/v1/projects/{project_id}/outline/{node_id}", json={"contentMarkdown": BODY})
    assert saved.status_code == 200, saved.text

    first = await _suggest(reviewer, revision_runner, project_id, node_id)
    # The editor wrote the text; the owner did not; the reviewer asked for it.
    assert await _kinds(editor) == [("suggestion_pending", "Recenzent")]
    assert await _kinds(authed_client) == []
    assert await _kinds(reviewer) == []

    # A second one is a line of its own; deciding one leaves the other waiting.
    second = await _suggest(reviewer, revision_runner, project_id, node_id)
    assert await _kinds(editor) == [("suggestion_pending", "Recenzent")] * 2
    assert (await editor.post(f"/api/v1/suggestions/{second}/reject")).status_code == 200
    items = (await editor.get("/api/v1/notifications")).json()["items"]
    assert [(i["kind"], i["commentId"]) for i in items] == [("suggestion_pending", first)]

    # A reader may not accept it: the line is not theirs any more.
    await authed_client.patch(f"/api/v1/projects/{project_id}/members/{editor_user.id}", json={"role": "reader"})
    assert [k for k, _ in await _kinds(editor)] == ["role_changed"]
    await authed_client.patch(f"/api/v1/projects/{project_id}/members/{editor_user.id}", json={"role": "editor"})

    # Decided, it waits on nobody and its line goes.
    assert (await editor.post(f"/api/v1/suggestions/{first}/reject")).status_code == 200
    assert [k for k, _ in await _kinds(editor)] == ["role_changed", "role_changed"]

    # The only writer of a section has left: the owner hears instead.
    leaver, leaver_user = await client_for("leaver@example.com")
    await share(session_factory, project_id, leaver_user, "editor")
    other = (await authed_client.post(f"/api/v1/projects/{project_id}/outline", json={"title": "Jiná"})).json()["id"]
    saved = await leaver.patch(f"/api/v1/projects/{project_id}/outline/{other}", json={"contentMarkdown": BODY})
    assert saved.status_code == 200, saved.text
    assert (await leaver.delete(f"/api/v1/projects/{project_id}/members/{leaver_user.id}")).status_code == 204
    await _suggest(reviewer, revision_runner, project_id, other)
    assert await _kinds(authed_client) == [("suggestion_pending", "Recenzent")]
    assert await _kinds(leaver) == []

    # An editor's own suggestion on their own text tells nobody: they decide it themselves.
    await _suggest(editor, revision_runner, project_id, node_id)
    assert [k for k, _ in await _kinds(editor)] == ["role_changed", "role_changed"]
    assert await _kinds(authed_client) == [("suggestion_pending", "Recenzent")]
