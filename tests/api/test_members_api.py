"""The members API (issue #341): list, share, change a role, remove, leave,
transfer; what a member who loses a right leaves behind; and the worker
refusing a run whose starter may no longer start runs."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from api.application.runs import STARTER_LOST_ACCESS_MESSAGE, GenerationService, _RunRefused
from api.core.settings import get_settings
from api.domain.models import Run, RunKind, RunOptions, RunStatus, User
from api.infrastructure.db.access_repository import SqlAlchemyAccessRepository
from api.infrastructure.db.models import NodeCommentRecord, RunRecord
from tests.api.conftest import share

PROJECT = {"title": "Shared book", "subtitle": "s", "authors": ["A"], "topic": "members"}


async def _project(client: AsyncClient) -> str:
    return (await client.post("/api/v1/projects", json=PROJECT)).json()["id"]


def _members(project_id: str) -> str:
    return f"/api/v1/projects/{project_id}/members"


async def test_the_owner_shares_changes_roles_and_removes(
    authed_client: AsyncClient, seeded_user: User, client_for
) -> None:
    project_id = await _project(authed_client)
    reader, reader_user = await client_for("Reader.Person@Example.com", "A Reader With A Long Name")
    assert (await reader.get(f"/api/v1/projects/{project_id}")).status_code == 404

    added = await authed_client.post(_members(project_id), json={"email": "reader.person@example.com", "role": "reader"})
    assert added.status_code == 201, added.text
    assert added.json() | {"addedAt": None} == {
        "userId": str(reader_user.id), "email": "reader.person@example.com",
        "displayName": "A Reader With A Long Name", "role": "reader", "isActive": True, "addedAt": None,
    }
    listing = (await reader.get(_members(project_id))).json()["items"]
    assert [(m["role"], m["email"]) for m in listing] == [
        ("owner", seeded_user.email), ("reader", "reader.person@example.com"),
    ]
    assert listing[0]["addedAt"] is None
    assert (await reader.get(f"/api/v1/projects/{project_id}")).json()["myRole"] == "reader"

    for body, status, code in (
        ({"email": "reader.person@example.com", "role": "editor"}, 409, "already_member"),
        ({"email": "nobody@example.com", "role": "editor"}, 404, "user_not_found"),
        ({"email": seeded_user.email, "role": "editor"}, 422, "already_owner"),
    ):
        response = await authed_client.post(_members(project_id), json=body)
        assert (response.status_code, response.json().get("code")) == (status, code), response.text
    assert (await authed_client.post(_members(project_id), json={"email": "x@y.z", "role": "owner"})).status_code == 422

    changed = await authed_client.patch(f"{_members(project_id)}/{reader_user.id}", json={"role": "editor"})
    assert (changed.status_code, changed.json()["role"]) == (200, "editor")
    missing = await authed_client.patch(f"{_members(project_id)}/{uuid.uuid4()}", json={"role": "editor"})
    assert (missing.status_code, missing.json()["code"]) == (404, "member_not_found")

    assert (await authed_client.delete(f"{_members(project_id)}/{reader_user.id}")).status_code == 204
    assert (await reader.get(f"/api/v1/projects/{project_id}")).status_code == 404
    assert (await reader.get("/api/v1/projects")).json()["total"] == 0


async def test_members_leave_but_do_not_remove_others_and_the_owner_cannot_leave(
    authed_client: AsyncClient, seeded_user: User, session_factory, client_for
) -> None:
    project_id = await _project(authed_client)
    editor, editor_user = await client_for("editor@example.com")
    other, other_user = await client_for("other@example.com")
    await share(session_factory, project_id, editor_user, "editor")
    await share(session_factory, project_id, other_user, "reviewer")

    for client, body in ((editor, {"email": "new@example.com", "role": "reader"}),):
        refused = await client.post(_members(project_id), json=body)
        assert (refused.status_code, refused.json()["code"]) == (403, "role_forbidden")
    refused = await editor.delete(f"{_members(project_id)}/{other_user.id}")
    assert (refused.status_code, refused.json()["code"]) == (403, "role_forbidden")
    refused = await editor.patch(f"{_members(project_id)}/{other_user.id}", json={"role": "editor"})
    assert refused.status_code == 403

    assert (await other.delete(f"{_members(project_id)}/{other_user.id}")).status_code == 204
    assert (await other.get(f"/api/v1/projects/{project_id}")).status_code == 404
    stays = await authed_client.delete(f"{_members(project_id)}/{seeded_user.id}")
    assert (stays.status_code, stays.json()["code"]) == (409, "owner_cannot_leave")


async def test_transfer_hands_the_project_to_a_member(
    authed_client: AsyncClient, seeded_user: User, session_factory, client_for
) -> None:
    project_id = await _project(authed_client)
    editor, editor_user = await client_for("heir@example.com")
    _, outsider = await client_for("stranger@example.com")
    await share(session_factory, project_id, editor_user, "editor")

    refused = await editor.post(f"/api/v1/projects/{project_id}/owner", json={"userId": str(editor_user.id)})
    assert (refused.status_code, refused.json()["code"]) == (403, "role_forbidden")
    stranger = await authed_client.post(f"/api/v1/projects/{project_id}/owner", json={"userId": str(outsider.id)})
    assert (stranger.status_code, stranger.json()["code"]) == (404, "member_not_found")

    moved = await authed_client.post(f"/api/v1/projects/{project_id}/owner", json={"userId": str(editor_user.id)})
    assert moved.status_code == 200, moved.text
    assert [(m["role"], m["userId"]) for m in moved.json()["items"]] == [
        ("owner", str(editor_user.id)), ("editor", str(seeded_user.id)),
    ]
    assert (await editor.get(f"/api/v1/projects/{project_id}")).json()["myRole"] == "owner"
    mine = (await authed_client.get(f"/api/v1/projects/{project_id}")).json()
    assert (mine["myRole"], mine["can"]["delete"], mine["can"]["edit"]) == ("editor", False, True)
    assert (await authed_client.delete(f"/api/v1/projects/{project_id}")).status_code == 403


async def _queued_run(session_factory, project_id: str, starter: User, status: RunStatus = RunStatus.queued) -> uuid.UUID:
    run_id = uuid.uuid4()
    async with session_factory() as session:
        session.add(RunRecord(id=run_id, project_id=uuid.UUID(project_id), kind=RunKind.full,
                              status=status, work_dir=f"/tmp/never/{run_id}", started_by=starter.id,
                              options={"outline": "project"}, queued_at=datetime.now(timezone.utc)))
        await session.commit()
    return run_id


async def _running_suggestion(session_factory, project_id: str, node_id: str, author: User) -> uuid.UUID:
    row = uuid.uuid4()
    now = datetime.now(timezone.utc)
    async with session_factory() as session:
        session.add(NodeCommentRecord(
            id=row, thread_id=row, kind="suggestion", status="running", author_id=author.id, body_markdown="",
            payload={"verb": "revise", "scope": "section"}, project_id=uuid.UUID(project_id),
            node_id=uuid.UUID(node_id), anchor=None, parent_id=None, created_at=now, updated_at=now,
        ))
        await session.commit()
    return row


async def _status(session_factory, record, row_id: uuid.UUID) -> str:
    async with session_factory() as session:
        value = await session.scalar(select(record.status).where(record.id == row_id))
    return value.value if hasattr(value, "value") else value


async def test_losing_a_right_cancels_the_work_that_needs_it(
    authed_client: AsyncClient, seeded_user: User, session_factory, client_for
) -> None:
    project_id = await _project(authed_client)
    node_id = (await authed_client.post(f"/api/v1/projects/{project_id}/outline", json={"title": "Ch"})).json()["id"]
    _, member = await client_for("busy@example.com")
    await share(session_factory, project_id, member, "editor")
    queued = await _queued_run(session_factory, project_id, member)
    owners_run = await _queued_run(session_factory, project_id, seeded_user)
    revising = await _running_suggestion(session_factory, project_id, node_id, member)

    # Reviewer: may no longer run (the queued run goes), may still suggest (the revision stays).
    assert (await authed_client.patch(f"{_members(project_id)}/{member.id}", json={"role": "reviewer"})).status_code == 200
    assert await _status(session_factory, RunRecord, queued) == "cancelled"
    assert await _status(session_factory, RunRecord, owners_run) == "queued"
    assert await _status(session_factory, NodeCommentRecord, revising) == "running"

    assert (await authed_client.delete(f"{_members(project_id)}/{member.id}")).status_code == 204
    assert await _status(session_factory, NodeCommentRecord, revising) == "cancelled"
    async with session_factory() as session:
        payload = await session.scalar(select(NodeCommentRecord.payload).where(NodeCommentRecord.id == revising))
    assert payload["cancelledBy"] == str(seeded_user.id)


@pytest.mark.parametrize("role, refused", [("reader", True), ("reviewer", True), ("editor", False), (None, True)])
async def test_the_worker_refuses_a_run_whose_starter_may_no_longer_run(
    role: str | None, refused: bool, authed_client: AsyncClient, session_factory, file_storage, client_for, tmp_path
) -> None:
    from api.infrastructure.db.repositories import SqlAlchemyProjectRepository
    from api.infrastructure.db.run_repository import SqlAlchemyRunRepository
    from tests.api.test_generation_service import _make_service

    project_id = await _project(authed_client)
    _, starter = await client_for("starter@example.com")
    if role is not None:
        await share(session_factory, project_id, starter, role)
    run = await _queued_run(session_factory, project_id, starter, RunStatus.running)  # as claimed
    async with session_factory() as session:
        claimed = await SqlAlchemyRunRepository(session).get(run)
        service = _make_service(
            session, file_storage, get_settings(), access_repository=SqlAlchemyAccessRepository(session)
        )
        if refused:
            finished = await service.execute(claimed)
            assert (finished.status, finished.error) == (RunStatus.failed, STARTER_LOST_ACCESS_MESSAGE)
        else:
            await service._check_starter(claimed)  # an editor's run goes on to the CLI
    assert (await SqlAlchemyProjectRepository(session_factory()).get(uuid.UUID(project_id))) is not None


async def test_role_changes_cancel_exactly_what_the_new_role_may_not_do(
    authed_client: AsyncClient, seeded_user: User, session_factory, client_for
) -> None:
    project_id = await _project(authed_client)
    node_id = (await authed_client.post(f"/api/v1/projects/{project_id}/outline", json={"title": "Ch"})).json()["id"]
    member_client, member = await client_for("mover@example.com")
    await share(session_factory, project_id, member, "reviewer")
    revising = await _running_suggestion(session_factory, project_id, node_id, member)
    # Up to editor, and editor to editor: nothing is cancelled.
    for role in ("editor", "editor"):
        assert (await authed_client.patch(f"{_members(project_id)}/{member.id}", json={"role": role})).status_code == 200
    queued = await _queued_run(session_factory, project_id, member)
    assert (await _status(session_factory, RunRecord, queued), await _status(session_factory, NodeCommentRecord, revising)) == ("queued", "running")
    # Down to reader: both go.
    assert (await authed_client.patch(f"{_members(project_id)}/{member.id}", json={"role": "reader"})).status_code == 200
    assert (await _status(session_factory, RunRecord, queued), await _status(session_factory, NodeCommentRecord, revising)) == ("cancelled", "cancelled")

    # Leaving cancels one's own work, by oneself.
    await authed_client.patch(f"{_members(project_id)}/{member.id}", json={"role": "editor"})
    again = await _running_suggestion(session_factory, project_id, node_id, member)
    assert (await member_client.delete(f"{_members(project_id)}/{member.id}")).status_code == 204
    async with session_factory() as session:
        payload = await session.scalar(select(NodeCommentRecord.payload).where(NodeCommentRecord.id == again))
    assert payload["cancelledBy"] == str(member.id)
    # A removed member may be shared again.
    back = await authed_client.post(_members(project_id), json={"email": member.email, "role": "reader"})
    assert (back.status_code, back.json()["role"]) == (201, "reader")


async def test_transfer_refusals(authed_client: AsyncClient, seeded_user: User, session_factory, client_for) -> None:
    from api.infrastructure.db.user_repository import SqlAlchemyUserRepository

    project_id = await _project(authed_client)
    _, sleeper = await client_for("sleeper@example.com")
    _, stranger = await client_for("asleep@example.com")
    await share(session_factory, project_id, sleeper, "editor")
    async with session_factory() as session:
        for user in (sleeper, stranger):
            await SqlAlchemyUserRepository(session).set_active(user.id, False)
    owner_url = f"/api/v1/projects/{project_id}/owner"
    for target, status, code in (
        (seeded_user.id, 422, "already_owner"),
        (sleeper.id, 422, "inactive_user"),
        (stranger.id, 404, "member_not_found"),  # a deactivated non-member is just a non-member
    ):
        response = await authed_client.post(owner_url, json={"userId": str(target)})
        assert (response.status_code, response.json()["code"]) == (status, code)


async def test_a_suggestion_started_as_its_author_loses_the_right_is_cancelled(
    authed_client: AsyncClient, session_factory, client_for, monkeypatch, fake_llm
) -> None:
    """The race the removal cannot see: the request passed its access check, then
    the removal committed and swept running work, then the suggestion was stored."""
    from api.application.access import AccessService
    from api.core.errors import NotFound

    project_id = await _project(authed_client)
    node = (await authed_client.post(f"/api/v1/projects/{project_id}/outline", json={"title": "Ch"})).json()
    await authed_client.patch(f"/api/v1/projects/{project_id}/outline/{node['id']}", json={"contentMarkdown": "Some text here."})
    reviewer, user = await client_for("racer@example.com")
    await share(session_factory, project_id, user, "reviewer")
    original = AccessService.project
    calls = {"n": 0}

    async def removed_after_the_rule(self, who, pid, capability):  # noqa: ANN001
        calls["n"] += 1
        if calls["n"] > 1:  # the re-check after the suggestion exists
            raise NotFound(f"project {pid} does not exist")
        return await original(self, who, pid, capability)

    fake_llm.latency_s = 5.0  # still running when the re-check refuses
    monkeypatch.setattr(AccessService, "project", removed_after_the_rule)
    started = await reviewer.post(
        f"/api/v1/projects/{project_id}/outline/{node['id']}/revisions",
        json={"verb": "revise", "scope": "section", "instruction": "Shorter."},
    )
    assert started.status_code == 404
    async with session_factory() as session:
        statuses = (await session.scalars(select(NodeCommentRecord.status).where(NodeCommentRecord.author_id == user.id))).all()
    assert statuses == ["cancelled"]
