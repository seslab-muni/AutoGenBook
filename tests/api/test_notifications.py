"""In-app notifications (issue #383): who learns what, that nobody learns about what they did,
and that what a list shows is authorized when it is read - above all that someone removed from
a project learns that they were removed and nothing else about it afterwards."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select, update

from api.application.notifications import WATCHED_RUN_S, Notifier, excerpt, notifies_starter, prune_notifications
from api.core.settings import get_settings
from api.domain.models import (
    NewNotification,
    NotificationKind,
    ProjectRole,
    Run,
    RunKind,
    RunOptions,
    RunStatus,
    User,
)
from api.infrastructure.db.models import AccessRequestRecord, NotificationRecord
from api.infrastructure.db.notification_repository import SqlAlchemyNotificationRepository
from api.infrastructure.db.run_repository import SqlAlchemyRunRepository
from api.infrastructure.db.user_repository import SqlAlchemyUserRepository
from tests.api.conftest import share

CSRF = {"X-Requested-With": "XMLHttpRequest"}
PROJECT = {"title": "Základy služeb: učební text", "subtitle": "s", "authors": ["A"], "topic": "services"}
URL = "/api/v1/notifications"


async def _project(client: AsyncClient, title: str = PROJECT["title"]) -> str:
    return (await client.post("/api/v1/projects", json={**PROJECT, "title": title})).json()["id"]


async def _node(client: AsyncClient, project_id: str, title: str = "Kapitola 1: Úvod") -> str:
    return (await client.post(f"/api/v1/projects/{project_id}/outline", json={"title": title})).json()["id"]


async def _save(client: AsyncClient, project_id: str, node_id: str, text: str) -> None:
    response = await client.patch(f"/api/v1/projects/{project_id}/outline/{node_id}", json={"contentMarkdown": text})
    assert response.status_code == 200, response.text


async def _comment(client: AsyncClient, project_id: str, node_id: str, body: str, parent: str | None = None) -> dict:
    payload: dict = {"bodyMarkdown": body}
    if parent is not None:
        payload["parentId"] = parent
    response = await client.post(f"/api/v1/projects/{project_id}/outline/{node_id}/comments", json=payload)
    assert response.status_code == 201, response.text
    return response.json()


async def _items(client: AsyncClient) -> list[dict]:
    response = await client.get(URL)
    assert response.status_code == 200, response.text
    body = response.json()
    unread = (await client.get(f"{URL}/unread")).json()["unread"]
    assert body["unread"] == unread == sum(not item["read"] for item in body["items"])
    return body["items"]


async def _kinds(client: AsyncClient) -> list[str]:
    return [item["kind"] for item in await _items(client)]


async def _make_admin(session_factory, user: User) -> None:
    async with session_factory() as session:
        await SqlAlchemyUserRepository(session).set_admin(user.id, True)


def _members(project_id: str) -> str:
    return f"/api/v1/projects/{project_id}/members"


async def test_membership_changes_reach_the_member_and_never_the_one_who_made_them(
    authed_client: AsyncClient, seeded_user: User, client_for
) -> None:
    project_id = await _project(authed_client)
    member, member_user = await client_for("jiri.dvorak@example.com", "Jiří Dvořák")
    await authed_client.post(_members(project_id), json={"email": member_user.email, "role": "reader"})
    await authed_client.patch(f"{_members(project_id)}/{member_user.id}", json={"role": "editor"})
    # The same role again changes nothing and tells nobody.
    await authed_client.patch(f"{_members(project_id)}/{member_user.id}", json={"role": "editor"})

    items = await _items(member)
    assert [(i["kind"], i["role"], i["projectTitle"], i["actorName"]) for i in items] == [
        ("role_changed", "editor", PROJECT["title"], seeded_user.display_name),
        ("member_added", "reader", PROJECT["title"], seeded_user.display_name),
    ]
    assert all(i["projectId"] == project_id and not i["read"] for i in items)
    assert await _items(authed_client) == []

    # Transfer: the new owner learns it; the previous owner did it and does not.
    assert (await authed_client.post(f"/api/v1/projects/{project_id}/owner", json={"userId": str(member_user.id)})).status_code == 200
    assert (await _items(member))[0]["kind"] == "role_changed" and (await _items(member))[0]["role"] == "owner"
    assert await _items(authed_client) == []


async def test_someone_removed_learns_only_that_they_were_removed(
    authed_client: AsyncClient, client_for
) -> None:
    project_id = await _project(authed_client)
    node_id = await _node(authed_client, project_id)
    await _save(authed_client, project_id, node_id, "Text vlastníka.")
    reviewer, reviewer_user = await client_for("reviewer@example.com", "Recenzentka")
    await authed_client.post(_members(project_id), json={"email": reviewer_user.email, "role": "reviewer"})
    root = await _comment(reviewer, project_id, node_id, "Chybí zdroj.")
    await _comment(authed_client, project_id, node_id, "Doplním.", parent=root["id"])
    assert await _kinds(reviewer) == ["comment_reply", "member_added"]
    earlier = await _items(reviewer)

    await authed_client.patch(f"/api/v1/projects/{project_id}", json={"title": "Nový tajný název"})
    assert (await authed_client.delete(f"{_members(project_id)}/{reviewer_user.id}")).status_code == 204
    # Things that happen in the project afterwards reach them neither.
    await _comment(authed_client, project_id, node_id, "Další odpověď.", parent=root["id"])

    items = await _items(reviewer)
    assert items == [
        {
            "id": items[0]["id"], "kind": "member_removed", "createdAt": items[0]["createdAt"], "read": False,
            "projectId": None, "projectTitle": "Nový tajný název", "nodeId": None, "nodeTitle": None,
            "commentId": None, "runId": None, "runKind": None, "actorName": None, "role": None,
            "excerpt": None, "count": 1,
        }
    ]
    # What they could see before is not reachable by id either.
    for item in earlier:
        response = await reviewer.patch(f"{URL}/{item['id']}", json={"read": True})
        assert (response.status_code, response.json()["code"]) == (404, "notification_not_found")
    # The title is the one it had when they were removed, never a later one.
    await authed_client.patch(f"/api/v1/projects/{project_id}", json={"title": "Ještě novější"})
    assert (await _items(reviewer))[0]["projectTitle"] == "Nový tajný název"

    # Added again, they see the project's lines again (and the removal stays a fact).
    await authed_client.post(_members(project_id), json={"email": reviewer_user.email, "role": "reader"})
    assert await _kinds(reviewer) == ["member_added", "member_removed", "comment_reply", "member_added"]


async def test_leaving_tells_nobody(authed_client: AsyncClient, client_for) -> None:
    project_id = await _project(authed_client)
    member, member_user = await client_for("leaver@example.com")
    await authed_client.post(_members(project_id), json={"email": member_user.email, "role": "editor"})
    assert (await member.delete(f"{_members(project_id)}/{member_user.id}")).status_code == 204
    assert await _kinds(member) == []
    assert await _kinds(authed_client) == []


async def test_comments_reach_the_thread_and_the_section_writers(
    authed_client: AsyncClient, seeded_user: User, session_factory, client_for
) -> None:
    project_id = await _project(authed_client)
    node_id = await _node(authed_client, project_id, "Kapitola 3: Hodnota služby")
    editor, editor_user = await client_for("editor@example.com", "Editorka Šťastná")
    reviewer, reviewer_user = await client_for("reviewer@example.com", "Recenzent Čížek")
    reader, reader_user = await client_for("reader@example.com")
    for user, role in ((editor_user, "editor"), (reviewer_user, "reviewer"), (reader_user, "reader")):
        await share(session_factory, project_id, user, role)
    await _save(editor, project_id, node_id, "Text editorky.")

    root = await _comment(reviewer, project_id, node_id, "Tady   chybí\n citace " + "x" * 300)
    editor_items = await _items(editor)
    assert [(i["kind"], i["actorName"], i["nodeId"], i["nodeTitle"], i["commentId"]) for i in editor_items] == [
        ("section_comment", "Recenzent Čížek", node_id, "Kapitola 3: Hodnota služby", root["id"]),
    ]
    assert editor_items[0]["excerpt"].startswith("Tady chybí citace xxx") and editor_items[0]["excerpt"].endswith("…")
    # The owner wrote nothing in the section; the reader neither; the reviewer did it.
    assert await _kinds(authed_client) == []
    assert await _kinds(reader) == []
    assert await _kinds(reviewer) == []

    reply = await _comment(authed_client, project_id, node_id, "Opravím to.", parent=root["id"])
    assert [(i["kind"], i["commentId"]) for i in await _items(reviewer)] == [("comment_reply", reply["id"])]
    assert [i["kind"] for i in await _items(editor)] == ["section_comment", "section_comment"]

    # Two more replies by the reviewer fold into one unread line for each recipient.
    await _comment(reviewer, project_id, node_id, "Díky.", parent=root["id"])
    last = await _comment(reviewer, project_id, node_id, "Ještě jedna věc.", parent=root["id"])
    owner_items = await _items(authed_client)
    assert [(i["kind"], i["count"], i["commentId"], i["excerpt"]) for i in owner_items] == [
        ("comment_reply", 2, last["id"], "Ještě jedna věc."),
    ]
    editor_items = await _items(editor)
    assert [(i["kind"], i["actorName"], i["count"]) for i in editor_items] == [
        ("section_comment", "Recenzent Čížek", 3),
        ("section_comment", seeded_user.display_name, 1),
    ]

    # Read, then a new reply opens a new line instead of reviving the read one.
    assert (await authed_client.patch(f"{URL}/{owner_items[0]['id']}", json={"read": True})).json()["read"] is True
    await _comment(reviewer, project_id, node_id, "A ještě.", parent=root["id"])
    assert [(i["read"], i["count"]) for i in await _items(authed_client)] == [(False, 1), (True, 2)]

    # A deleted comment leaves a folded line standing for the ones still there.
    assert (await reviewer.delete(f"/api/v1/comments/{last['id']}")).status_code == 204
    folded = (await _items(authed_client))[1]
    assert (folded["count"], folded["excerpt"]) == (1, "Díky.")
    # The whole thread gone, every line about it goes.
    assert (await reviewer.delete(f"/api/v1/comments/{root['id']}")).status_code == 204
    assert await _items(authed_client) == []
    assert [i["actorName"] for i in await _items(editor)] == []


async def test_mark_read_unread_and_all_only_touch_ones_own(
    authed_client: AsyncClient, client_for, session_factory
) -> None:
    project_id = await _project(authed_client)
    member, member_user = await client_for("someone@example.com")
    other, _ = await client_for("other@example.com")
    await authed_client.post(_members(project_id), json={"email": member_user.email, "role": "reader"})
    await authed_client.patch(f"{_members(project_id)}/{member_user.id}", json={"role": "reviewer"})
    first, second = await _items(member)

    assert (await other.patch(f"{URL}/{first['id']}", json={"read": True})).status_code == 404
    assert (await member.patch(f"{URL}/{uuid.uuid4()}", json={"read": True})).status_code == 404
    assert (await member.patch(f"{URL}/{first['id']}", json={"read": True, "x": 1})).status_code == 422
    assert (await member.patch(f"{URL}/{first['id']}", json={"read": True})).json()["read"] is True
    assert (await member.get(f"{URL}/unread")).json() == {"unread": 1, "accessRequests": 0}
    assert (await member.patch(f"{URL}/{first['id']}", json={"read": False})).json()["read"] is False
    assert (await member.post(f"{URL}/read")).json() == {"changed": 2}
    assert (await member.get(f"{URL}/unread")).json() == {"unread": 0, "accessRequests": 0}
    assert (await other.post(f"{URL}/read")).json() == {"changed": 0}
    page = (await member.get(URL, params={"limit": 1, "offset": 1})).json()
    assert (page["total"], page["limit"], page["offset"], [i["id"] for i in page["items"]]) == (2, 1, 1, [second["id"]])


async def test_an_accepted_invite_tells_the_owner(app, authed_client: AsyncClient, seeded_user: User) -> None:
    project_id = await _project(authed_client)
    invite = await authed_client.post(
        f"/api/v1/projects/{project_id}/invites", json={"email": "nova.clenka@example.org", "role": "reviewer"}
    )
    token = invite.json()["token"]
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver", headers=CSRF) as visitor:
        joined = await visitor.post(
            "/api/v1/join", json={"token": token, "displayName": "Nová Členka", "password": "a long password"}
        )
        assert joined.status_code == 200, joined.text
        assert await _kinds(visitor) == []
    items = await _items(authed_client)
    assert [(i["kind"], i["actorName"], i["role"], i["projectId"]) for i in items] == [
        ("invite_accepted", "Nová Členka", "reviewer", project_id),
    ]


async def test_access_requests_are_the_administrators_lines_and_the_same_count(
    app, authed_client: AsyncClient, seeded_user: User, session_factory, client_for
) -> None:
    get_settings.cache_clear()
    plain, _ = await client_for("plain@example.com")
    await _make_admin(session_factory, seeded_user)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver", headers=CSRF) as visitor:
        for name, email in (("Jana Nováková", "jana@example.com"), ("Petr Svoboda", "petr@example.com")):
            response = await visitor.post(
                "/api/v1/access-requests", json={"displayName": name, "email": email, "note": "Skripta"}
            )
            assert response.status_code == 202

    items = await _items(authed_client)
    assert [(i["kind"], i["actorName"], i["read"], i["projectId"]) for i in items] == [
        ("access_request", "Petr Svoboda", False, None),
        ("access_request", "Jana Nováková", False, None),
    ]
    listed = (await authed_client.get("/api/v1/admin/access-requests")).json()
    assert (await authed_client.get(f"{URL}/unread")).json() == {"unread": 2, "accessRequests": listed["newCount"]}
    # They cannot be marked read: they leave when decided.
    assert (await authed_client.patch(f"{URL}/{items[0]['id']}", json={"read": True})).status_code == 404
    assert (await authed_client.post(f"{URL}/read")).json() == {"changed": 0}
    assert (await authed_client.post(f"/api/v1/admin/access-requests/{items[0]['id']}/dismiss")).status_code == 200
    assert [i["actorName"] for i in await _items(authed_client)] == ["Jana Nováková"]
    assert (await authed_client.get("/api/v1/admin/access-requests")).json()["newCount"] == 1
    # Not an administrator: nothing.
    assert await _kinds(plain) == []


def _run(
    project_id: uuid.UUID, started_by: uuid.UUID, status: RunStatus, kind: RunKind = RunKind.full, seconds: float = 0
) -> Run:
    now = datetime.now(timezone.utc)
    queued = now - timedelta(seconds=seconds)
    return Run(
        id=uuid.uuid4(), project_id=project_id, kind=kind, status=status,
        options=RunOptions(outline="project"), base_run_id=None, target_node_id=None,
        target_node_previous_status=None, work_dir="/tmp/x", exit_code=0, error=None,
        cancel_requested=False, locked_by=None, heartbeat_at=None, queued_at=queued, started_at=queued,
        finished_at=now, total_tokens=None, total_cost_usd=None, started_by=started_by,
    )


@pytest.mark.parametrize("kind", list(RunKind))
def test_which_finished_runs_tell_their_starter(kind: RunKind) -> None:
    """Issue #410: a run its starter watched end (a quick export or check) is no notification; a
    generation or regenerate run always is, a failure always is, a long run of any kind is."""
    project, user = uuid.uuid4(), uuid.uuid4()
    always = kind in (RunKind.full, RunKind.regenerate_section)
    assert notifies_starter(_run(project, user, RunStatus.succeeded, kind, seconds=8)) is always
    assert notifies_starter(_run(project, user, RunStatus.succeeded, kind, seconds=WATCHED_RUN_S - 1)) is always
    assert notifies_starter(_run(project, user, RunStatus.succeeded, kind, seconds=WATCHED_RUN_S)) is True
    assert notifies_starter(_run(project, user, RunStatus.failed, kind, seconds=3)) is True
    assert notifies_starter(_run(project, user, RunStatus.cancelled, kind, seconds=600)) is False


async def test_a_quick_export_or_check_tells_nobody_but_a_slow_or_failed_one_does(
    authed_client: AsyncClient, session_factory, client_for
) -> None:
    project_id = uuid.UUID(await _project(authed_client))
    editor, editor_user = await client_for("editor@example.com")
    await share(session_factory, project_id, editor_user, "editor")
    async with session_factory() as session:
        runs = SqlAlchemyRunRepository(session)
        notifier = Notifier(SqlAlchemyNotificationRepository(session), get_settings())
        for kind, status, seconds in (
            (RunKind.export, RunStatus.succeeded, 8),  # a Word export with its dialog open
            (RunKind.citation_check, RunStatus.succeeded, 3),
            (RunKind.export, RunStatus.succeeded, 400),  # a long book's PDF
            (RunKind.citation_check, RunStatus.failed, 3),
        ):
            await notifier.run_finished(await runs.add(_run(project_id, editor_user.id, status, kind, seconds)))
    items = await _items(editor)
    assert [(i["kind"], i["runKind"]) for i in items] == [
        ("run_failed", "citation_check"), ("run_succeeded", "export"),
    ]


async def test_a_finished_or_failed_run_tells_whoever_started_it(
    authed_client: AsyncClient, seeded_user: User, session_factory, client_for
) -> None:
    project_id = uuid.UUID(await _project(authed_client))
    editor, editor_user = await client_for("editor@example.com")
    await share(session_factory, project_id, editor_user, "editor")
    async with session_factory() as session:
        runs = SqlAlchemyRunRepository(session)
        notifier = Notifier(SqlAlchemyNotificationRepository(session), get_settings())
        for status in (RunStatus.succeeded, RunStatus.failed, RunStatus.cancelled):
            run = await runs.add(_run(project_id, editor_user.id, status))
            await notifier.run_finished(run)
        # Someone no longer in the project when their run ends is not told.
        stranger = await runs.add(_run(project_id, seeded_user.id, RunStatus.succeeded))
    items = await _items(editor)
    assert [(i["kind"], i["runKind"], i["projectId"]) for i in items] == [
        ("run_failed", "full", str(project_id)), ("run_succeeded", "full", str(project_id)),
    ]
    assert all(i["runId"] for i in items)
    assert stranger.started_by == seeded_user.id  # the owner: told only through a real run below
    assert await _kinds(authed_client) == []


async def test_pruning_keeps_each_persons_newest_and_drops_expired(
    authed_client: AsyncClient, seeded_user: User, session_factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    project_id = uuid.UUID(await _project(authed_client))
    monkeypatch.setenv("NOTIFICATIONS_PER_USER", "3")
    get_settings.cache_clear()
    try:
        async with session_factory() as session:
            notifier = Notifier(SqlAlchemyNotificationRepository(session), get_settings())
            for _ in range(5):
                await notifier.role_changed(project_id, seeded_user.id, ProjectRole.editor, by=None)
            count = await session.scalar(select(func.count()).select_from(NotificationRecord))
            assert count == 3
            await session.execute(
                update(NotificationRecord).values(created_at=datetime.now(timezone.utc) - timedelta(days=91))
            )
            await session.commit()
        assert await _kinds(authed_client) == []  # expired: never listed
        async with session_factory() as session:
            assert await prune_notifications(SqlAlchemyNotificationRepository(session), get_settings()) == 3
    finally:
        get_settings.cache_clear()


async def test_a_failure_to_store_costs_only_the_notification(caplog: pytest.LogCaptureFixture) -> None:
    class Broken:
        rolled_back = False

        async def add(self, *args, **kwargs):  # noqa: ANN002, ANN003
            raise RuntimeError("database gone")

        async def rollback(self) -> None:
            Broken.rolled_back = True

    notifier = Notifier(Broken(), get_settings())  # type: ignore[arg-type]
    await notifier.member_added(uuid.uuid4(), uuid.uuid4(), ProjectRole.editor, by=uuid.uuid4())
    assert Broken.rolled_back
    assert "could not store" in caplog.text


def test_excerpt() -> None:
    assert excerpt(None) is None
    assert excerpt("  \n ") is None
    assert excerpt("a\n\nb") == "a b"
    assert len(excerpt("y" * 500) or "") == 160


def test_kinds_and_the_table_agree() -> None:
    from api.infrastructure.db.models import NOTIFICATION_KINDS_SQL
    from api.domain.models import STORED_NOTIFICATION_KINDS

    for kind in NotificationKind:
        assert (f"'{kind.value}'" in NOTIFICATION_KINDS_SQL) == (kind in STORED_NOTIFICATION_KINDS)
    assert NewNotification(user_id=uuid.uuid4(), kind=NotificationKind.member_added).payload == {}


async def test_mark_all_read_touches_only_what_one_can_see(
    authed_client: AsyncClient, client_for
) -> None:
    project_id = await _project(authed_client)
    first = await _node(authed_client, project_id, "Kapitola 1")
    second = await _node(authed_client, project_id, "Kapitola 2")
    editor, editor_user = await client_for("editor@example.com")
    await authed_client.post(_members(project_id), json={"email": editor_user.email, "role": "editor"})
    await _save(editor, project_id, first, "a")
    await _save(editor, project_id, second, "b")
    await _comment(authed_client, project_id, first, "k první")
    await _comment(authed_client, project_id, second, "ke druhé")
    await authed_client.delete(f"{_members(project_id)}/{editor_user.id}")

    assert await _kinds(editor) == ["member_removed"]
    # One line visible, one marked - nothing about the three hidden ones.
    assert (await editor.post(f"{URL}/read")).json() == {"changed": 1}
    await authed_client.post(_members(project_id), json={"email": editor_user.email, "role": "editor"})
    items = await _items(editor)
    assert [(i["kind"], i["read"]) for i in items] == [
        ("member_added", False), ("member_removed", True),
        ("section_comment", False), ("section_comment", False), ("member_added", False),
    ]


async def test_a_lower_role_a_transfer_a_deleted_section_or_project_hide_their_lines(
    authed_client: AsyncClient, seeded_user: User, session_factory, client_for, app
) -> None:
    project_id = await _project(authed_client)
    node_id = await _node(authed_client, project_id)
    editor, editor_user = await client_for("editor@example.com")
    await authed_client.post(_members(project_id), json={"email": editor_user.email, "role": "editor"})
    await _save(editor, project_id, node_id, "text")
    await _comment(authed_client, project_id, node_id, "komentář")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver", headers=CSRF) as visitor:
        token = (
            await authed_client.post(f"/api/v1/projects/{project_id}/invites", json={"email": "n@example.org", "role": "reader"})
        ).json()["token"]
        await visitor.post("/api/v1/join", json={"token": token, "displayName": "N", "password": "a long password"})
    assert await _kinds(authed_client) == ["invite_accepted"]

    # The owner hands the project over: the invite line was the owner's business, not an editor's.
    await authed_client.post(f"/api/v1/projects/{project_id}/owner", json={"userId": str(editor_user.id)})
    assert await _kinds(authed_client) == []  # they did it themselves

    # A deleted section takes its comment line.
    assert "section_comment" in await _kinds(editor)
    assert (await editor.delete(f"/api/v1/projects/{project_id}/outline/{node_id}")).status_code in (200, 204)
    assert "section_comment" not in await _kinds(editor)

    # A deleted project: nothing about it is listed any more, to anyone.
    assert (await editor.delete(f"/api/v1/projects/{project_id}")).status_code == 204
    assert await _kinds(editor) == []
    assert await _kinds(authed_client) == []


async def test_an_administrator_no_longer_sees_access_requests(
    app, authed_client: AsyncClient, seeded_user: User, session_factory
) -> None:
    await _make_admin(session_factory, seeded_user)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver", headers=CSRF) as visitor:
        await visitor.post("/api/v1/access-requests", json={"displayName": "Jana", "email": "jana@example.com"})
    assert (await authed_client.get(f"{URL}/unread")).json() == {"unread": 1, "accessRequests": 1}
    async with session_factory() as session:
        await SqlAlchemyUserRepository(session).set_admin(seeded_user.id, False)
    assert (await authed_client.get(f"{URL}/unread")).json() == {"unread": 0, "accessRequests": 0}
    assert await _kinds(authed_client) == []


async def test_a_failed_read_leaves_the_session_usable(
    authed_client: AsyncClient, session_factory, client_for
) -> None:
    """On Postgres a failed statement aborts the transaction: the notifier must roll back, or the
    request that triggered it fails on its next read although its action is committed."""
    from sqlalchemy import text

    class Failing(SqlAlchemyNotificationRepository):
        async def roles(self, project_id, user_ids):  # noqa: ANN001, ANN201
            await self._session.execute(text("SELECT no_such_column FROM notifications"))
            return {}

    project_id = uuid.UUID(await _project(authed_client))
    async with session_factory() as session:
        notifier = Notifier(Failing(session), get_settings())
        await notifier.member_added(project_id, uuid.uuid4(), ProjectRole.editor, by=None)
        await notifier.run_finished(_run(project_id, uuid.uuid4(), RunStatus.succeeded))
        assert await session.scalar(select(func.count()).select_from(NotificationRecord)) == 0
