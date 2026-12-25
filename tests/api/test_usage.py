"""Usage per person and per project (issue #364): what runs and copilot requests
consumed, from what is stored - for oneself, a project's owner and administrators."""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

from httpx import AsyncClient

from api.domain.models import RunKind, RunStatus, User
from api.infrastructure.db.models import NodeCommentRecord, RunEventRecord, RunRecord
from api.infrastructure.db.user_repository import SqlAlchemyUserRepository
from tests.api.conftest import share

PROJECT = {"title": "Spent", "subtitle": "", "authors": ["A"], "topic": "usage"}
NOW = datetime.now(timezone.utc)


async def _project(client: AsyncClient, title: str = "Spent") -> tuple[str, str]:
    project_id = (await client.post("/api/v1/projects", json={**PROJECT, "title": title})).json()["id"]
    node_id = (await client.post(f"/api/v1/projects/{project_id}/outline", json={"title": "Ch"})).json()["id"]
    return project_id, node_id


async def _run(session_factory, project_id: str, user: User | None, *, tokens: int | None, cost: float | None,
               own_key: bool = False, finished: datetime | None = NOW, queued: datetime | None = None) -> None:
    run_id = uuid.uuid4()
    queued = queued or (finished or NOW) - timedelta(minutes=30)
    async with session_factory() as session:
        session.add(RunRecord(
            id=run_id, project_id=uuid.UUID(project_id), kind=RunKind.full,
            status=RunStatus.succeeded if finished else RunStatus.queued,
            work_dir="/tmp/none", started_by=user.id if user else None, queued_at=queued,
            started_at=finished - timedelta(minutes=29) if finished else None, finished_at=finished,
            options={"outline": "project"}, total_tokens=tokens, total_cost_usd=cost,
        ))
        await session.flush()
        if own_key:
            session.add(RunEventRecord(run_id=run_id, seq=1, ts=finished, level="info", stage="setup",
                                       message="Using the starting user's own LLM API key",
                                       payload={"llmKeySource": "user", "llmKeyLast4": "abcd"}))
        await session.commit()


async def _suggestion(session_factory, project_id: str, node_id: str, user: User, *, tokens: int | None,
                      cost: float | None) -> None:
    row_id = uuid.uuid4()
    async with session_factory() as session:
        session.add(NodeCommentRecord(
            id=row_id, thread_id=row_id, project_id=uuid.UUID(project_id), node_id=uuid.UUID(node_id),
            kind="suggestion", status="rejected", author_id=user.id, body_markdown="", anchor=None,
            parent_id=None, payload={"verb": "revise", "usage": {"total_tokens": tokens, "total_cost_usd": cost}},
            created_at=NOW, updated_at=NOW,
        ))
        await session.commit()


async def test_own_project_and_administrator_views(
    authed_client: AsyncClient, seeded_user: User, session_factory, client_for
) -> None:
    project_id, node_id = await _project(authed_client)
    other_project, _ = await _project(authed_client, "Other book")
    editor, karel = await client_for("karel.usage@example.com", "Karel")
    await share(session_factory, project_id, karel, "editor")

    await _run(session_factory, project_id, seeded_user, tokens=1000, cost=0.5, own_key=True)
    await _run(session_factory, project_id, seeded_user, tokens=500, cost=None)
    await _run(session_factory, project_id, karel, tokens=2000, cost=1.25)
    await _run(session_factory, other_project, seeded_user, tokens=10, cost=0.01)
    await _run(session_factory, project_id, karel, tokens=999, cost=9.0, finished=NOW - timedelta(days=60))
    await _suggestion(session_factory, project_id, node_id, karel, tokens=300, cost=0.02)

    since = (NOW - timedelta(days=30)).isoformat()
    # Oneself: per project.
    mine = (await authed_client.get("/api/v1/usage", params={"since": since})).json()
    by_project = {row["projectTitle"]: row for row in mine["rows"]}
    assert set(by_project) == {"Spent", "Other book"}
    spent = by_project["Spent"]
    assert (spent["runs"], spent["runTokens"], spent["runCostUsd"]) == (2, 1500, 0.5)
    assert (spent["ownKeyRuns"], spent["ownKeyTokens"], spent["unpriced"]) == (1, 1000, 1)
    assert spent["suggestions"] == 0 and spent["tokens"] == 1500

    # The project's owner: per person; the period leaves the old run out.
    project = (await authed_client.get(f"/api/v1/projects/{project_id}/usage", params={"since": since})).json()
    by_person = {row["userName"]: row for row in project["rows"]}
    assert by_person["Karel"]["runs"] == 1 and by_person["Karel"]["suggestions"] == 1
    assert by_person["Karel"]["tokens"] == 2300 and by_person["Karel"]["costUsd"] == 1.27
    assert project["rows"][0]["userName"] == "Karel"  # largest spend first
    everything = (await authed_client.get(f"/api/v1/projects/{project_id}/usage")).json()
    assert {r["userName"]: r["runs"] for r in everything["rows"]}["Karel"] == 2

    # An editor sees their own usage, not the project's.
    refused = await editor.get(f"/api/v1/projects/{project_id}/usage")
    assert refused.status_code == 403 and refused.json()["code"] == "role_forbidden"
    karels = (await editor.get("/api/v1/usage", params={"since": since})).json()["rows"]
    assert [(r["projectTitle"], r["runs"], r["suggestions"]) for r in karels] == [("Spent", 1, 1)]

    # Administrators: every account and project.
    assert (await authed_client.get("/api/v1/admin/usage")).status_code == 403
    async with session_factory() as session:
        await SqlAlchemyUserRepository(session).set_admin(seeded_user.id, True)
    admin = (await authed_client.get("/api/v1/admin/usage", params={"since": since})).json()
    assert {(r["userName"], r["projectTitle"]) for r in admin["rows"]} == {
        (seeded_user.display_name, "Spent"), (seeded_user.display_name, "Other book"), ("Karel", "Spent"),
    }


async def test_the_period_must_be_ordered(authed_client: AsyncClient) -> None:
    response = await authed_client.get(
        "/api/v1/usage", params={"since": NOW.isoformat(), "until": (NOW - timedelta(days=1)).isoformat()}
    )
    assert response.status_code == 422


async def test_edges_of_what_is_counted(
    authed_client: AsyncClient, seeded_user: User, session_factory, client_for
) -> None:
    project_id, node_id = await _project(authed_client)
    reviewer, rita = await client_for("rita.usage@example.com", "Rita")
    await share(session_factory, project_id, rita, "reviewer")
    await _run(session_factory, project_id, seeded_user, tokens=100, cost=0.2, own_key=True)
    await _run(session_factory, project_id, seeded_user, tokens=300, cost=0.3)
    await _run(session_factory, project_id, seeded_user, tokens=None, cost=None)  # never reported: left out
    await _run(session_factory, project_id, None, tokens=50, cost=None)  # started by nobody known
    # Queued only (a requeued run's totals of an earlier attempt), dated by when it was queued.
    await _run(session_factory, project_id, seeded_user, tokens=7, cost=None, finished=None,
               queued=NOW - timedelta(days=3))
    await _suggestion(session_factory, project_id, node_id, rita, tokens=None, cost=None)  # no usage: left out
    await _suggestion(session_factory, project_id, node_id, rita, tokens=40, cost=None)

    rows = (await authed_client.get(f"/api/v1/projects/{project_id}/usage")).json()["rows"]
    by_person = {row["userName"]: row for row in rows}
    me = by_person[seeded_user.display_name]
    assert (me["runs"], me["runTokens"], me["unpriced"]) == (3, 407, 1)
    assert (me["ownKeyRuns"], me["ownKeyTokens"], me["ownKeyCostUsd"], me["runCostUsd"]) == (1, 100, 0.2, 0.5)
    assert by_person[None]["runs"] == 1 and by_person[None]["unpriced"] == 1
    assert (by_person["Rita"]["suggestions"], by_person["Rita"]["unpriced"]) == (1, 1)

    # `until` bounds the period; a time without a zone is UTC.
    until = (NOW - timedelta(days=1)).replace(tzinfo=None).isoformat()
    earlier = (await authed_client.get(f"/api/v1/projects/{project_id}/usage", params={"until": until})).json()
    assert [(r["userName"], r["runs"], r["runTokens"]) for r in earlier["rows"]] == [(seeded_user.display_name, 1, 7)]

    refused = await reviewer.get(f"/api/v1/projects/{project_id}/usage")
    assert refused.status_code == 403 and refused.json()["code"] == "role_forbidden"
