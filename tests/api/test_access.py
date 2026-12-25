"""Private projects (issue #341): every `/api/v1` route has exactly one access
rule; an outsider learns nothing about a project (404, the same body as an id
that does not exist); each role is refused exactly what its capabilities leave
out (403 `role_forbidden`); and the side doors (file ids, run/comment/suggestion
ids, streams, lists) are closed."""

from __future__ import annotations

import io
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest
from fastapi import APIRouter, Depends
from httpx import AsyncClient

from api.application.access import ROLE_CAPABILITIES, Capability
from api.core.settings import get_settings
from api.domain.models import (
    ArtifactKind,
    File,
    FileKind,
    ProjectRole,
    RunKind,
    RunStatus,
    SourceFigure,
    User,
)
from api.infrastructure.db.figure_repository import SqlAlchemySourceFigureRepository
from api.infrastructure.db.models import LibraryEntryRecord, NodeCommentRecord, RunArtifactRecord, RunRecord
from api.presentation.access import (
    project_rule,
    public,
    run_rule,
    signed_in,
    verify_access_rules,
)
from api.presentation.schemas.projects import ProjectPermissions
from engine.figures.mine import MINER_VERSION
from tests.api.conftest import share

_HTTP_METHODS = ("get", "post", "put", "patch", "delete")
_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_PLACEHOLDER = re.compile(r"\{([^}]+)\}")
_PUBLIC = {
    ("post", "/api/v1/auth/login"),
    ("get", "/api/v1/health"),
    ("get", "/api/v1/ready"),
    ("post", "/api/v1/join"),
    ("post", "/api/v1/join/lookup"),
    ("post", "/api/v1/access-requests"),
}
PROJECT = {"title": "Access walk", "subtitle": "s", "authors": ["A"], "topic": "roles"}
BODY = "Quantum error correction protects quantum information. It explains how errors are detected."


def _operations(app) -> list[tuple[str, str, str]]:
    """(method, path, x-access) of every documented `/api/v1` operation."""
    out = []
    for path, item in app.openapi()["paths"].items():
        for method in _HTTP_METHODS:
            if method in item and path.startswith("/api/v1"):
                out.append((method, path, item[method].get("x-access")))
    return out


# --------------------------------------------------------------- static rules


def test_every_operation_declares_a_rule_matching_its_path(app) -> None:
    operations = _operations(app)
    assert len(operations) > 70
    for method, path, rule in operations:
        assert rule, f"{method} {path} has no x-access"
        kind = rule.split(":")[0]
        if path.startswith("/api/v1/admin/") or path == "/api/v1/admin":
            assert kind == "admin", (method, path, rule)
        elif kind == "admin":
            raise AssertionError(f"{method} {path}: the admin rule outside /admin")
        elif "{project_id}" in path:
            assert kind == "project", (method, path, rule)
        elif "{run_id}" in path:
            assert kind == "run", (method, path, rule)
        elif "{comment_id}" in path:
            assert kind == "comment", (method, path, rule)
        elif "{suggestion_id}" in path:
            assert kind == "suggestion", (method, path, rule)
        elif "{file_id}" in path:
            assert kind == "file", (method, path, rule)
        else:
            assert kind in ("user", "public"), (method, path, rule)
        assert (kind == "public") == ((method, path) in _PUBLIC), (method, path, rule)


def _router_with(*dependencies) -> APIRouter:
    router = APIRouter()

    @router.get("/projects/{project_id}/thing", dependencies=[Depends(d) for d in dependencies])
    async def thing(project_id: uuid.UUID) -> None:
        return None

    return router


def test_the_app_refuses_a_route_without_one_fitting_rule() -> None:
    for dependencies, message in (
        ((), "0 access rules"),
        ((project_rule(Capability.read), project_rule(Capability.edit)), "2 access rules"),
        ((signed_in,), "needs a project rule"),
        ((run_rule(Capability.read),), "needs a project rule"),
    ):
        with pytest.raises(RuntimeError, match=message):
            verify_access_rules(_router_with(*dependencies), public_mount=False)
    with pytest.raises(RuntimeError, match="public mount"):
        verify_access_rules(_router_with(project_rule(Capability.read)), public_mount=True)
    public_router = APIRouter()

    @public_router.get("/open", dependencies=[Depends(public)])
    async def open_route() -> None:
        return None

    with pytest.raises(RuntimeError, match="public mount"):
        verify_access_rules(public_router, public_mount=False)
    verify_access_rules(public_router, public_mount=True)


def test_the_capability_matrix() -> None:
    """The owner's decisions of 2026-12-24/25, in one table: a change here is a
    change of policy."""
    c = Capability
    reader = {c.read}
    reviewer = reader | {c.comment, c.resolve_own, c.suggest}
    editor = reviewer | {
        c.resolve, c.dismiss_review, c.accept_suggestions, c.edit, c.sources, c.run,
        c.cancel_runs, c.settings, c.duplicate,
    }
    owner = editor | {c.share, c.delete, c.transfer, c.usage}
    assert ROLE_CAPABILITIES == {
        ProjectRole.owner: owner, ProjectRole.editor: editor,
        ProjectRole.reviewer: reviewer, ProjectRole.reader: reader,
    }
    assert set(ProjectPermissions.model_fields) == {cap.value for cap in Capability} - {"read"}


# --------------------------------------------------------------------- world


class World:
    """One project with one of everything an id can point at, owned by the
    `authed_client` user."""

    ids: dict[str, str]
    owner: User
    upload_id: str


async def _world(owner_client: AsyncClient, owner: User, session_factory, file_storage, tmp_path) -> World:
    world = World()
    world.owner = owner
    project_id = (await owner_client.post("/api/v1/projects", json=PROJECT)).json()["id"]
    pid = uuid.UUID(project_id)
    node = (await owner_client.post(f"/api/v1/projects/{project_id}/outline", json={"title": "Ch 1"})).json()
    await owner_client.patch(f"/api/v1/projects/{project_id}/outline/{node['id']}", json={"contentMarkdown": BODY})
    upload = await owner_client.post(
        "/api/v1/files", files={"file": ("notes.md", b"# Notes\n\nSome text.", "text/markdown")}
    )
    world.upload_id = upload.json()["id"]
    source = (await owner_client.post(f"/api/v1/projects/{project_id}/sources", json={"fileId": world.upload_id})).json()
    invite = (
        await owner_client.post(
            f"/api/v1/projects/{project_id}/invites", json={"email": "invited@example.com", "role": "reader"}
        )
    ).json()["invite"]
    comment = (
        await owner_client.post(
            f"/api/v1/projects/{project_id}/outline/{node['id']}/comments", json={"bodyMarkdown": "A note"}
        )
    ).json()
    now = datetime.now(timezone.utc)
    review_id, suggestion_id, run_id, artifact_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    entry_id = uuid.uuid4()
    figure = SourceFigure(
        id=uuid.uuid4(), project_id=pid, source_id=uuid.UUID(source["id"]), figure_key=f"fig_walk_{uuid.uuid4().hex[:8]}_page_1_1",
        locator="page", number=1, position=1, label="", caption_original="Original", caption=None, context="",
        description="", kind="", origin="vector", width=10, height=10, sha256="a" * 64, phash="0" * 16,
        confidence=0.5, mined_excluded=False, mined_exclude_reason=None, user_excluded=None, bbox=None,
        storage_key="figures/walk.png", thumb_storage_key="figures/walk.thumb.jpg", source_sha256="f" * 64,
        miner=MINER_VERSION, created_at=now - timedelta(days=1), updated_at=now - timedelta(days=1), deleted_at=None,
    )
    await file_storage.put(figure.storage_key, io.BytesIO(b"png"), "image/png")
    await file_storage.put(figure.thumb_storage_key, io.BytesIO(b"jpg"), "image/jpeg")
    await file_storage.put(f"artifacts/{artifact_id}", io.BytesIO(b"# Book"), "text/markdown")
    async with session_factory() as session:
        await SqlAlchemySourceFigureRepository(session).save_many([figure])
        common = dict(project_id=pid, node_id=uuid.UUID(node["id"]), anchor=None, parent_id=None,
                      created_at=now, updated_at=now)
        session.add(NodeCommentRecord(id=review_id, thread_id=review_id, kind="review", status="open",
                                      author_id=None, body_markdown="An issue", payload={}, **common))
        session.add(NodeCommentRecord(
            id=suggestion_id, thread_id=suggestion_id, kind="suggestion", status="pending", author_id=owner.id,
            body_markdown="", payload={"verb": "revise", "scope": "section", "originalMarkdown": BODY,
                                       "replacementMarkdown": BODY + " More.", "hunks": [], "params": {}},
            **common,
        ))
        session.add(RunRecord(id=run_id, project_id=pid, kind=RunKind.full, status=RunStatus.succeeded,
                              work_dir=str(tmp_path / "run"), started_by=owner.id, queued_at=now,
                              started_at=now, finished_at=now, options={"outline": "project"}))
        session.add(File(id=artifact_id, storage_key=f"artifacts/{artifact_id}", filename="book.md",
                         content_type="text/markdown", size_bytes=6, sha256="b" * 64, kind=FileKind.artifact,
                         kb_eligible=False, created_at=now))
        await session.flush()
        session.add(RunArtifactRecord(run_id=run_id, file_id=artifact_id, kind=ArtifactKind.markdown,
                                      relative_path="out/book.md"))
        session.add(LibraryEntryRecord(id=entry_id, project_id=pid, record={"id": "e", "type": "book", "title": "Kniha"},
                                       created_at=now))
        await session.commit()
    world.ids = {
        "project_id": project_id, "node_id": node["id"], "source_id": source["id"],
        "figure_id": str(figure.id), "figure_key": figure.figure_key, "run_id": str(run_id),
        "comment_id": comment["id"], "suggestion_id": str(suggestion_id), "file_id": str(artifact_id),
        "user_id": str(owner.id),
        "invite_id": invite["id"],
        "entry_id": str(entry_id),
    }
    versions = (await owner_client.get(f"/api/v1/projects/{project_id}/outline/{node['id']}/versions")).json()
    world.ids["version_id"] = versions["items"][0]["id"]
    return world


def _fill(path: str, ids: dict[str, str]) -> str:
    return _PLACEHOLDER.sub(lambda m: ids[m.group(1)], path)


def _access_not_found(rule: str, ids: dict[str, str]) -> str:
    kind = rule.split(":")[0]
    if kind == "file":
        return f"file {ids['file_id']} not found"
    return f"{kind} {ids[kind + '_id']} does not exist"


async def _call(client: AsyncClient, method: str, url: str):
    if method in ("post", "put", "patch"):
        return await client.request(method.upper(), url, json={})
    return await client.request(method.upper(), url)


# Routes whose service refines the route's rule by the object (whose thread, whose
# suggestion, which verb): a member the route admits may still get `role_forbidden`;
# `test_reviewers_resolve_their_own_threads_and_withdraw_their_own_suggestions` covers them.
_DECIDED_PER_OBJECT = {
    ("post", "/api/v1/comments/{comment_id}/resolve"),
    ("delete", "/api/v1/comments/{comment_id}"),
    ("post", "/api/v1/suggestions/{suggestion_id}/reject"),
    ("post", "/api/v1/projects/{project_id}/outline/{node_id}/revisions"),
    ("delete", "/api/v1/projects/{project_id}/members/{user_id}"),
}


def _walk_order(operation: tuple[str, str, str]) -> tuple[int, int]:
    """Reads and writes first, deletions last (comments before sources before
    nodes before the project), so one world serves a whole role."""
    method, path, _ = operation
    if method != "delete":
        return (0, 0)
    for rank, part in enumerate(("/comments/", "/sources/", "/outline/", "/projects/")):
        if part in path:
            return (1, rank)
    return (1, 9)


def _id_operations(app) -> list[tuple[str, str, str]]:
    return sorted(
        (op for op in _operations(app) if op[2].split(":")[0] not in ("user", "public", "admin")),
        key=_walk_order,
    )


def _normalized(response) -> dict[str, Any]:
    body = response.json()
    return {k: _UUID.sub("<id>", v) if isinstance(v, str) else v for k, v in body.items()}


async def test_an_outsider_learns_nothing(
    app, authed_client: AsyncClient, seeded_user: User, session_factory, file_storage, tmp_path, client_for
) -> None:
    world = await _world(authed_client, seeded_user, session_factory, file_storage, tmp_path)
    outsider, _ = await client_for("outsider@example.com")
    checked = 0
    for method, path, rule in _id_operations(app):
        response = await _call(outsider, method, _fill(path, world.ids))
        assert response.status_code == 404, (method, path, response.status_code, response.text)
        assert response.json()["detail"] == _access_not_found(rule, world.ids), (method, path, response.text)
        random_ids = {name: str(uuid.uuid4()) if name != "figure_key" else world.ids[name] for name in world.ids}
        unknown = await _call(outsider, method, _fill(path, random_ids))
        assert unknown.status_code == 404 and _normalized(unknown) == _normalized(response), (method, path)
        checked += 1
    assert checked > 55
    # Lists and files: nothing of the project shows anywhere.
    listing = (await outsider.get("/api/v1/projects")).json()
    assert (listing["total"], listing["items"]) == (0, [])
    assert (await outsider.get("/api/v1/files")).json()["total"] == 0
    for file_id in (world.upload_id, world.ids["file_id"]):
        assert (await outsider.get(f"/api/v1/files/{file_id}/content")).status_code == 404
        assert (await outsider.delete(f"/api/v1/files/{file_id}")).status_code == 404


@pytest.mark.parametrize("role", ["editor", "reviewer", "reader"])
async def test_each_role_is_refused_exactly_what_it_lacks(
    role: str, app, authed_client: AsyncClient, seeded_user: User, session_factory, file_storage, tmp_path, client_for
) -> None:
    world = await _world(authed_client, seeded_user, session_factory, file_storage, tmp_path)
    member, user = await client_for(f"{role}@example.com")
    await share(session_factory, world.ids["project_id"], user, role)
    capabilities = ROLE_CAPABILITIES[ProjectRole(role)]
    refused = allowed = 0
    for method, path, rule in _id_operations(app):
        if path.endswith("/events/stream"):
            continue  # an allowed stream never ends here; covered below
        kind, need = rule.split(":")
        response = await _call(member, method, _fill(path, world.ids))
        where = (role, method, path, response.status_code, response.text[:300])
        if kind == "file":
            may = need == "read"
        else:
            may = Capability(need) in capabilities
        if may:
            if (method, path) not in _DECIDED_PER_OBJECT:
                assert not (response.status_code == 403 and response.json().get("code") == "role_forbidden"), where
            assert not (
                response.status_code == 404
                and response.json().get("detail") == _access_not_found(rule, world.ids)
            ), where
            allowed += 1
        elif kind == "file":
            assert (response.status_code, response.json().get("code")) == (403, "not_uploader"), where
        else:
            assert (response.status_code, response.json().get("code")) == (403, "role_forbidden"), where
            refused += 1
    assert allowed > 20
    assert refused > (0 if role == "editor" else 15)
    project = (await member.get(f"/api/v1/projects/{world.ids['project_id']}")).status_code
    assert project in (200, 404)  # 404: the editor deleted a node/source above, not the project


async def test_project_lists_and_details_carry_the_role_and_what_it_allows(
    authed_client: AsyncClient, seeded_user: User, session_factory, client_for
) -> None:
    mine = (await authed_client.post("/api/v1/projects", json=PROJECT)).json()
    assert mine["myRole"] == "owner" and all(mine["can"].values())
    other_client, other = await client_for("other@example.com")
    theirs = (await other_client.post("/api/v1/projects", json={**PROJECT, "title": "Theirs"})).json()
    hidden = (await other_client.post("/api/v1/projects", json={**PROJECT, "title": "Hidden"})).json()
    await share(session_factory, theirs["id"], seeded_user, "reviewer")

    listing = (await authed_client.get("/api/v1/projects")).json()
    assert listing["total"] == 2
    by_id = {item["id"]: item for item in listing["items"]}
    assert set(by_id) == {mine["id"], theirs["id"]} and hidden["id"] not in by_id
    assert by_id[theirs["id"]]["myRole"] == "reviewer"
    assert by_id[theirs["id"]]["can"] == {
        name: name in ("comment", "resolveOwn", "suggest") for name in mine["can"]
    }
    detail = (await authed_client.get(f"/api/v1/projects/{theirs['id']}")).json()
    assert (detail["myRole"], detail["can"]) == ("reviewer", by_id[theirs["id"]]["can"])
    # A copy is the copier's own, members not copied.
    copy = await other_client.post(f"/api/v1/projects/{theirs['id']}/duplicate")
    assert copy.json()["myRole"] == "owner"
    assert (await authed_client.get(f"/api/v1/projects/{copy.json()['id']}")).status_code == 404


# --------------------------------------------------------------- side doors


async def test_a_body_may_only_name_ones_own_upload(
    authed_client: AsyncClient, client_for, session_factory
) -> None:
    upload = await authed_client.post(
        "/api/v1/files", files={"file": ("mine.md", b"# Mine\n\n1. One\n2. Two\n", "text/markdown")}
    )
    file_id = upload.json()["id"]
    other, other_user = await client_for("thief@example.com")
    own_project = (await other.post("/api/v1/projects", json=PROJECT)).json()["id"]
    attempts = (
        ("post", f"/api/v1/projects/{own_project}/sources", {"fileId": file_id}, f"file {file_id} does not exist"),
        ("post", "/api/v1/projects", {**PROJECT, "sources": [{"fileId": file_id}]}, f"file {file_id} does not exist"),
        ("post", f"/api/v1/projects/{own_project}/outline/parse", {"fileId": file_id}, f"file {file_id} not found"),
    )
    for method, url, body, detail in attempts:
        response = await other.request(method.upper(), url, json=body)
        assert (response.status_code, response.json().get("detail")) == (404, detail), (url, response.text)
    assert (await other.get("/api/v1/projects")).json()["total"] == 1  # the refused create left nothing
    # The owner of the upload may attach it; a member of that project reads it, but only the
    # uploader may delete it.
    project = (await authed_client.post("/api/v1/projects", json={**PROJECT, "sources": [{"fileId": file_id}]}))
    assert project.status_code == 201, project.text
    await share(session_factory, project.json()["id"], other_user, "reader")
    assert (await other.get(f"/api/v1/files/{file_id}/content")).status_code == 200
    refused = await other.delete(f"/api/v1/files/{file_id}")
    assert (refused.status_code, refused.json()["code"]) == (403, "not_uploader")
    assert (await other.get("/api/v1/files")).json()["total"] == 0
    assert (await authed_client.get("/api/v1/files")).json()["total"] == 1


async def test_body_ids_are_scoped_only_where_checked(app) -> None:
    """Every request body that names a file is one of the three checked above;
    a new one must get the same check (`AccessService.require_own_upload`)."""
    schema = app.openapi()
    components = schema["components"]["schemas"]

    def names_a_file(ref_or_schema: dict, seen: set[str]) -> bool:
        if "$ref" in ref_or_schema:
            name = ref_or_schema["$ref"].rsplit("/", 1)[-1]
            if name in seen:
                return False
            return names_a_file(components[name], seen | {name})
        props = ref_or_schema.get("properties", {})
        if "fileId" in props:
            return True
        nested = [*props.values(), *ref_or_schema.get("anyOf", []), *ref_or_schema.get("allOf", [])]
        if "items" in ref_or_schema:
            nested.append(ref_or_schema["items"])
        return any(isinstance(n, dict) and names_a_file(n, seen) for n in nested)

    found = set()
    for path, item in schema["paths"].items():
        for method in _HTTP_METHODS:
            body = item.get(method, {}).get("requestBody", {}).get("content", {}).get("application/json")
            if body and names_a_file(body["schema"], set()):
                found.add((method, path))
    assert found == {
        ("post", "/api/v1/projects"),
        ("post", "/api/v1/projects/{project_id}/sources"),
        ("post", "/api/v1/projects/{project_id}/outline/parse"),
    }


async def test_reviewers_resolve_their_own_threads_and_withdraw_their_own_suggestions(
    authed_client: AsyncClient, seeded_user: User, session_factory, file_storage, tmp_path, client_for
) -> None:
    world = await _world(authed_client, seeded_user, session_factory, file_storage, tmp_path)
    reviewer, user = await client_for("rev@example.com")
    await share(session_factory, world.ids["project_id"], user, "reviewer")
    pid, nid = world.ids["project_id"], world.ids["node_id"]
    own = (await reviewer.post(f"/api/v1/projects/{pid}/outline/{nid}/comments", json={"bodyMarkdown": "Mine"})).json()
    assert (await reviewer.post(f"/api/v1/comments/{own['id']}/resolve", json={})).status_code == 200
    assert (await reviewer.post(f"/api/v1/comments/{own['id']}/resolve", json={"resolved": False})).status_code == 200
    for target in (world.ids["comment_id"], await _review_card(session_factory, world)):
        refused = await reviewer.post(f"/api/v1/comments/{target}/resolve", json={})
        assert (refused.status_code, refused.json()["code"]) == (403, "role_forbidden")
    review = await _review_card(session_factory, world)
    refused = await reviewer.delete(f"/api/v1/comments/{review}")
    assert (refused.status_code, refused.json()["code"]) == (403, "role_forbidden")
    # Someone else's suggestion: no; their own: withdrawn.
    refused = await reviewer.post(f"/api/v1/suggestions/{world.ids['suggestion_id']}/reject")
    assert (refused.status_code, refused.json()["code"]) == (403, "role_forbidden")
    mine = await _suggestion(session_factory, world, author=user)
    assert (await reviewer.post(f"/api/v1/suggestions/{mine}/reject")).status_code == 200
    rewrite = await reviewer.post(
        f"/api/v1/projects/{pid}/outline/{nid}/revisions", json={"verb": "rewrite", "scope": "section"}
    )
    assert (rewrite.status_code, rewrite.json()["code"]) == (403, "role_forbidden")
    # The owner may do all of it.
    assert (await authed_client.post(f"/api/v1/comments/{own['id']}/resolve", json={})).status_code == 200
    assert (await authed_client.delete(f"/api/v1/comments/{review}")).status_code == 204


async def _review_card(session_factory, world: World) -> str:
    card = uuid.uuid4()
    now = datetime.now(timezone.utc)
    async with session_factory() as session:
        session.add(NodeCommentRecord(
            id=card, thread_id=card, kind="review", status="open", author_id=None, body_markdown="Issue",
            payload={}, project_id=uuid.UUID(world.ids["project_id"]), node_id=uuid.UUID(world.ids["node_id"]),
            anchor=None, parent_id=None, created_at=now, updated_at=now,
        ))
        await session.commit()
    return str(card)


async def _suggestion(session_factory, world: World, *, author: User) -> str:
    row = uuid.uuid4()
    now = datetime.now(timezone.utc)
    async with session_factory() as session:
        session.add(NodeCommentRecord(
            id=row, thread_id=row, kind="suggestion", status="pending", author_id=author.id, body_markdown="",
            payload={"verb": "revise", "scope": "section"}, project_id=uuid.UUID(world.ids["project_id"]),
            node_id=uuid.UUID(world.ids["node_id"]), anchor=None, parent_id=None, created_at=now, updated_at=now,
        ))
        await session.commit()
    return str(row)


async def test_streams_end_when_access_ends(
    authed_client: AsyncClient, seeded_user: User, session_factory, file_storage, tmp_path, client_for
) -> None:
    from api.application.access import ProjectAccess
    from api.infrastructure.db.member_repository import SqlAlchemyMemberRepository
    from api.presentation.access import still_reads
    from api.presentation.routers.revisions import _stream_suggestion_events
    from api.presentation.routers.runs import _stream_events

    world = await _world(authed_client, seeded_user, session_factory, file_storage, tmp_path)
    _, user = await client_for("leaving@example.com")
    await share(session_factory, world.ids["project_id"], user, "reader")
    pid = uuid.UUID(world.ids["project_id"])
    check = still_reads(ProjectAccess(project_id=pid, user=user, role=ProjectRole.reader))
    async with session_factory() as session:
        assert await check(session)
        await SqlAlchemyMemberRepository(session).remove(pid, user.id, removed_by=seeded_user.id)
    async with session_factory() as session:
        assert not await check(session)

    async def connected() -> bool:
        return False

    # The run already finished: an allowed stream would end with `done`; this one ends with nothing.
    run_events = [e async for e in _stream_events(uuid.UUID(world.ids["run_id"]), 0, connected, session_factory, 0.01, still_allowed=check)]
    assert run_events == []
    suggestion_events = [
        e async for e in _stream_suggestion_events(
            uuid.UUID(world.ids["suggestion_id"]), 0, connected, session_factory, 0.01, still_allowed=check
        )
    ]
    assert suggestion_events == []
    allowed = [e async for e in _stream_events(uuid.UUID(world.ids["run_id"]), 0, connected, session_factory, 0.01)]
    assert allowed and allowed[-1]["event"] == "done"


async def test_observe_mode_denies_nothing_and_logs_what_it_would(
    authed_client: AsyncClient, seeded_user: User, session_factory, client_for, monkeypatch, caplog
) -> None:
    project = (await authed_client.post("/api/v1/projects", json=PROJECT)).json()
    outsider, _ = await client_for("watcher@example.com")
    reader, reader_user = await client_for("quiet@example.com")
    await share(session_factory, project["id"], reader_user, "reader")
    monkeypatch.setenv("PROJECT_ACCESS", "observe")
    get_settings.cache_clear()
    try:
        with caplog.at_level("WARNING", logger="api.access"):
            seen = await outsider.get(f"/api/v1/projects/{project['id']}")
            assert seen.status_code == 200 and seen.json()["myRole"] is None and all(seen.json()["can"].values())
            listing = (await outsider.get("/api/v1/projects")).json()
            assert [item["id"] for item in listing["items"]] == [project["id"]]
            renamed = await reader.patch(f"/api/v1/projects/{project['id']}", json={"title": "Renamed"})
            assert renamed.status_code == 200, renamed.text
            unknown = await outsider.get(f"/api/v1/projects/{uuid.uuid4()}")
            assert unknown.status_code == 404
        messages = [record.getMessage() for record in caplog.records if record.name == "api.access"]
        assert any("not a member" in m and project["id"] in m for m in messages)
        assert any("capability settings" in m and "role reader" in m for m in messages)
    finally:
        get_settings.cache_clear()


async def test_another_projects_ids_under_a_members_project_find_nothing(
    app, authed_client: AsyncClient, seeded_user: User, session_factory, file_storage, tmp_path, client_for
) -> None:
    """Every id after the project's in a path (node, source, figure, run, user) is
    looked up within that project: an editor of A naming B's objects under A's
    path reaches nothing of B."""
    a = await _world(authed_client, seeded_user, session_factory, file_storage, tmp_path / "a")
    b = await _world(authed_client, seeded_user, session_factory, file_storage, tmp_path / "b")
    editor, user = await client_for("crossing@example.com")
    await share(session_factory, a.ids["project_id"], user, "editor")
    mixed = {**b.ids, "project_id": a.ids["project_id"], "user_id": str(seeded_user.id)}
    checked = 0
    for method, path, rule in _id_operations(app):
        secondary = set(_PLACEHOLDER.findall(path)) - {"project_id", "user_id"}
        if not rule.startswith("project:") or not secondary or path.endswith("/events/stream"):
            continue
        response = await _call(editor, method, _fill(path, mixed))
        # The invite routes need `share`, which this editor lacks: refused before any lookup.
        # Their scoping is walked by the owner in test_invites.py.
        refused = (
            "/invites" in path
            and response.status_code == 403
            and response.json().get("code") == "role_forbidden"
        )
        assert response.status_code in (404, 422) or refused, (method, path, response.status_code, response.text[:300])
        checked += 1
    assert checked > 15
    # B is untouched.
    node = await authed_client.get(f"/api/v1/projects/{b.ids['project_id']}/outline/{b.ids['node_id']}")
    assert node.status_code == 200 and node.json()["contentMarkdown"] == BODY


def test_the_app_refuses_an_id_no_service_scopes() -> None:
    router = APIRouter()

    @router.get("/projects/{project_id}/things/{thing_id}", dependencies=[Depends(project_rule(Capability.read))])
    async def thing(project_id: uuid.UUID, thing_id: uuid.UUID) -> None:
        return None

    with pytest.raises(RuntimeError, match="thing_id"):
        verify_access_rules(router, public_mount=False)


async def test_a_removed_member_finds_nothing_any_more(
    authed_client: AsyncClient, seeded_user: User, session_factory, file_storage, tmp_path, client_for
) -> None:
    from api.infrastructure.db.member_repository import SqlAlchemyMemberRepository

    world = await _world(authed_client, seeded_user, session_factory, file_storage, tmp_path)
    member, user = await client_for("gone@example.com")
    await share(session_factory, world.ids["project_id"], user, "editor")
    urls = (
        f"/api/v1/projects/{world.ids['project_id']}",
        f"/api/v1/runs/{world.ids['run_id']}",
        f"/api/v1/comments/{world.ids['comment_id']}",
        f"/api/v1/files/{world.ids['file_id']}/content",
    )
    for url in urls:
        assert (await member.get(url)).status_code == 200, url
    async with session_factory() as session:
        await SqlAlchemyMemberRepository(session).remove(uuid.UUID(world.ids["project_id"]), user.id, removed_by=None)
    for url in urls:
        assert (await member.get(url)).status_code == 404, url
    assert (await member.get("/api/v1/projects")).json()["total"] == 0


async def test_observe_mode_still_refuses_what_would_outlast_it(
    authed_client: AsyncClient, client_for, monkeypatch
) -> None:
    upload = await authed_client.post("/api/v1/files", files={"file": ("x.md", b"# X\n\nText.", "text/markdown")})
    project = (await authed_client.post("/api/v1/projects", json=PROJECT)).json()
    outsider, _ = await client_for("lurker@example.com")
    own = (await outsider.post("/api/v1/projects", json=PROJECT)).json()["id"]
    monkeypatch.setenv("PROJECT_ACCESS", "observe")
    get_settings.cache_clear()
    try:
        attach = await outsider.post(f"/api/v1/projects/{own}/sources", json={"fileId": upload.json()["id"]})
        assert attach.status_code == 404
        assert (await outsider.post(f"/api/v1/projects/{project['id']}/duplicate")).status_code == 404
        assert (await outsider.get(f"/api/v1/projects/{project['id']}")).status_code == 200
    finally:
        get_settings.cache_clear()
