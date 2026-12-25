"""Invite links (issue #348): an owner invites an e-mail with a role and hands the link over;
the invitee joins - creating an account when the e-mail has none."""

from __future__ import annotations

import uuid

import pytest
from httpx import ASGITransport, AsyncClient

from api.core.settings import get_settings
from api.domain.models import User
from tests.api.conftest import share

CSRF = {"X-Requested-With": "XMLHttpRequest"}
PROJECT = {"title": "Invited book", "subtitle": "s", "authors": ["A"], "topic": "invites"}


def _anonymous(app) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver", headers=CSRF)


async def _project(client: AsyncClient) -> str:
    return (await client.post("/api/v1/projects", json=PROJECT)).json()["id"]


async def _invite(client: AsyncClient, project_id: str, email: str, role: str = "reviewer") -> dict:
    response = await client.post(f"/api/v1/projects/{project_id}/invites", json={"email": email, "role": role})
    assert response.status_code == 201, response.text
    return response.json()


async def test_an_invite_creates_the_account_and_lands_in_the_project(app, authed_client: AsyncClient) -> None:
    project_id = await _project(authed_client)
    created = await _invite(authed_client, project_id, "Candidate.Person@Example.org", "reviewer")
    assert created["invite"]["email"] == "candidate.person@example.org"
    token = created["token"]
    pending = (await authed_client.get(f"/api/v1/projects/{project_id}/invites")).json()["items"]
    assert [(i["email"], i["role"]) for i in pending] == [("candidate.person@example.org", "reviewer")]
    assert (await authed_client.get(f"/api/v1/projects/{project_id}/members")).json()["invitesEnabled"] is True

    async with _anonymous(app) as visitor:
        info = (await visitor.post("/api/v1/join/lookup", json={"token": token})).json()
        assert info == {
            "kind": "invite", "email": "candidate.person@example.org", "accountExists": False,
            "projectTitle": PROJECT["title"], "role": "reviewer",
        }
        missing = await visitor.post("/api/v1/join", json={"token": token, "password": "a long password"})
        assert (missing.status_code, missing.json()["code"]) == (422, "name_and_password_required")
        joined = await visitor.post(
            "/api/v1/join", json={"token": token, "displayName": "Candidate Person", "password": "a long password"}
        )
        assert joined.status_code == 200, joined.text
        assert joined.json()["projectId"] == project_id
        detail = (await visitor.get(f"/api/v1/projects/{project_id}")).json()
        assert detail["myRole"] == "reviewer"
        again = await visitor.post(
            "/api/v1/join", json={"token": token, "displayName": "Someone Else", "password": "another long one"}
        )
        assert (again.status_code, again.json()["code"]) == (404, "link_invalid")
    assert (await authed_client.get(f"/api/v1/projects/{project_id}/invites")).json()["items"] == []


async def test_an_existing_account_joins_from_its_own_session_and_the_answer_hides_it(
    app, authed_client: AsyncClient, authed_client_2: AsyncClient, seeded_user_2: User, client_for
) -> None:
    project_id = await _project(authed_client)
    for_existing = await _invite(authed_client, project_id, seeded_user_2.email, "editor")
    for_new = await _invite(authed_client, project_id, "nobody.yet@example.org", "editor")
    # The owner gets the same answer either way.
    assert set(for_existing) == set(for_new) and set(for_existing["invite"]) == set(for_new["invite"])
    token = for_existing["token"]

    async with _anonymous(app) as visitor:
        assert (await visitor.post("/api/v1/join/lookup", json={"token": token})).json()["accountExists"] is True
        refused = await visitor.post("/api/v1/join", json={"token": token})
        assert (refused.status_code, refused.json()["code"]) == (409, "sign_in_required")
    stranger, _ = await client_for("stranger@example.com")
    wrong = await stranger.post("/api/v1/join", json={"token": token})
    assert (wrong.status_code, wrong.json()["code"]) == (409, "sign_in_required")

    accepted = await authed_client_2.post("/api/v1/join", json={"token": token})
    assert accepted.status_code == 200, accepted.text
    assert (await authed_client_2.get(f"/api/v1/projects/{project_id}")).json()["myRole"] == "editor"


async def test_invites_are_replaced_revoked_and_refused_where_they_should_be(
    app, authed_client: AsyncClient, authed_client_2: AsyncClient, seeded_user: User, seeded_user_2: User,
    session_factory,
) -> None:
    project_id = await _project(authed_client)
    first = await _invite(authed_client, project_id, "twice@example.org")
    second = await _invite(authed_client, project_id, "twice@example.org", "reader")
    async with _anonymous(app) as visitor:
        assert (await visitor.post("/api/v1/join/lookup", json={"token": first["token"]})).status_code == 404
        assert (await visitor.post("/api/v1/join/lookup", json={"token": second["token"]})).status_code == 200
    revoked = await authed_client.delete(f"/api/v1/projects/{project_id}/invites/{second['invite']['id']}")
    assert revoked.status_code == 204
    async with _anonymous(app) as visitor:
        assert (await visitor.post("/api/v1/join/lookup", json={"token": second["token"]})).status_code == 404
    again = await authed_client.delete(f"/api/v1/projects/{project_id}/invites/{second['invite']['id']}")
    assert (again.status_code, again.json()["code"]) == (404, "invite_not_found")

    own = await authed_client.post(f"/api/v1/projects/{project_id}/invites", json={"email": seeded_user.email, "role": "reader"})
    assert (own.status_code, own.json()["code"]) == (422, "already_owner")
    await share(session_factory, project_id, seeded_user_2, "editor")
    refused = await authed_client_2.post(f"/api/v1/projects/{project_id}/invites", json={"email": "x@example.org", "role": "reader"})
    assert (refused.status_code, refused.json()["code"]) == (403, "role_forbidden")

    # A member who opens an invite keeps their place.
    member_invite = await _invite(authed_client, project_id, seeded_user_2.email, "reader")
    assert (await authed_client_2.post("/api/v1/join", json={"token": member_invite["token"]})).status_code == 200
    assert (await authed_client_2.get(f"/api/v1/projects/{project_id}")).json()["myRole"] == "editor"


async def test_a_deployment_without_invites(
    app, authed_client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    project_id = await _project(authed_client)
    token = (await _invite(authed_client, project_id, "late@example.org"))["token"]
    monkeypatch.setenv("ACCOUNT_INVITES", "off")
    get_settings.cache_clear()
    try:
        refused = await authed_client.post(f"/api/v1/projects/{project_id}/invites", json={"email": "x@example.org", "role": "reader"})
        assert (refused.status_code, refused.json()["code"]) == (403, "invites_disabled")
        assert (await authed_client.get(f"/api/v1/projects/{project_id}/members")).json()["invitesEnabled"] is False
        async with _anonymous(app) as visitor:
            stale = await visitor.post("/api/v1/join/lookup", json={"token": token})
            assert (stale.status_code, stale.json()["code"]) == (404, "link_invalid")
        for method, path in (("GET", f"/api/v1/projects/{project_id}/invites"), ("DELETE", f"/api/v1/projects/{project_id}/invites/{uuid.uuid4()}")):
            off = await authed_client.request(method, path)
            assert (off.status_code, off.json()["code"]) == (403, "invites_disabled")
        async with _anonymous(app) as visitor:
            used = await visitor.post("/api/v1/join", json={"token": token, "displayName": "L", "password": "a long password"})
            assert (used.status_code, used.json()["code"]) == (404, "link_invalid")
    finally:
        monkeypatch.delenv("ACCOUNT_INVITES")
        get_settings.cache_clear()
    # Back on: the link was never spent.
    async with _anonymous(app) as visitor:
        assert (await visitor.post("/api/v1/join/lookup", json={"token": token})).status_code == 200


async def test_a_revoked_invite_answers_like_an_unknown_token(app, authed_client: AsyncClient) -> None:
    project_id = await _project(authed_client)
    made = await _invite(authed_client, project_id, "gone@example.org")
    await authed_client.delete(f"/api/v1/projects/{project_id}/invites/{made['invite']['id']}")
    async with _anonymous(app) as visitor:
        def shape(response):
            return response.status_code, {k: v for k, v in response.json().items() if k != "instance"}

        for path, extra in (("/api/v1/join/lookup", {}), ("/api/v1/join", {"displayName": "G", "password": "a long password"})):
            revoked = await visitor.post(path, json={"token": made["token"], **extra})
            unknown = await visitor.post(path, json={"token": "never-issued-" + "y" * 30, **extra})
            assert shape(revoked) == shape(unknown)
            assert shape(revoked)[0] == 404


async def test_an_owner_reaches_only_their_own_projects_invites(
    authed_client: AsyncClient, authed_client_2: AsyncClient
) -> None:
    mine = await _project(authed_client)
    theirs = await _project(authed_client_2)
    their_invite = (await _invite(authed_client_2, theirs, "theirs@example.org"))["invite"]
    wrong = await authed_client.delete(f"/api/v1/projects/{mine}/invites/{their_invite['id']}")
    assert (wrong.status_code, wrong.json()["code"]) == (404, "invite_not_found")
    assert [i["id"] for i in (await authed_client_2.get(f"/api/v1/projects/{theirs}/invites")).json()["items"]] == [their_invite["id"]]
    assert (await authed_client.get(f"/api/v1/projects/{theirs}/invites")).status_code == 404


async def test_an_invite_to_a_deactivated_account_is_a_dead_link(
    app, authed_client: AsyncClient, authed_client_2: AsyncClient, seeded_user_2: User, session_factory
) -> None:
    from api.infrastructure.db.user_repository import SqlAlchemyUserRepository

    project_id = await _project(authed_client)
    token = (await _invite(authed_client, project_id, seeded_user_2.email))["token"]
    async with session_factory() as session:
        await SqlAlchemyUserRepository(session).set_active(seeded_user_2.id, False)
    async with _anonymous(app) as visitor:
        for path in ("/api/v1/join/lookup", "/api/v1/join"):
            dead = await visitor.post(path, json={"token": token})
            assert (dead.status_code, dead.json()["code"]) == (404, "link_invalid")


async def test_an_invite_needs_an_e_mail_address(authed_client: AsyncClient) -> None:
    project_id = await _project(authed_client)
    for email in ("foo", "   x", "a@b", "two words@example.org"):
        bad = await authed_client.post(f"/api/v1/projects/{project_id}/invites", json={"email": email, "role": "reader"})
        assert bad.status_code == 422, email


async def test_a_failed_acceptance_leaves_the_link_usable(
    app, authed_client: AsyncClient, session_factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    from api.infrastructure.db.member_repository import SqlAlchemyMemberRepository

    project_id = await _project(authed_client)
    token = (await _invite(authed_client, project_id, "flaky@example.org"))["token"]

    async def boom(*args, **kwargs):  # noqa: ANN002, ANN003
        raise RuntimeError("the database went away")

    monkeypatch.setattr(SqlAlchemyMemberRepository, "add", boom)
    async with _anonymous(app) as visitor:
        with pytest.raises(RuntimeError):
            await visitor.post("/api/v1/join", json={"token": token, "displayName": "F", "password": "a long password"})
    monkeypatch.undo()
    async with _anonymous(app) as visitor:
        assert (await visitor.post("/api/v1/join/lookup", json={"token": token})).json()["accountExists"] is False
        joined = await visitor.post("/api/v1/join", json={"token": token, "displayName": "F", "password": "a long password"})
        assert joined.status_code == 200



async def test_invites_are_limited_to_the_admitted_domains(
    app, authed_client: AsyncClient, session_factory, seeded_user: User, seeded_user_2: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Issue #355: `ACCOUNT_EMAIL_DOMAINS` limits invites, not sharing with an existing account,
    accounts an administrator creates, or invites made before it was set."""
    from api.infrastructure.db.user_repository import SqlAlchemyUserRepository

    project_id = await _project(authed_client)
    earlier = (await _invite(authed_client, project_id, "earlier@example.org"))["token"]
    monkeypatch.setenv("ACCOUNT_EMAIL_DOMAINS", "muni.cz, =mail.example.net")
    get_settings.cache_clear()
    try:
        listing = (await authed_client.get(f"/api/v1/projects/{project_id}/members")).json()
        assert listing["inviteDomains"] == [
            {"domain": "muni.cz", "subdomains": True},
            {"domain": "mail.example.net", "subdomains": False},
        ]
        for address in ("Someone@FI.MUNI.cz", "x@muni.cz", "x@mail.example.net"):
            await _invite(authed_client, project_id, address)
        for address in ("x@evilmuni.cz", "x@muni.cz.example.org", "x@sub.mail.example.net", "x@munі.cz"):
            refused = await authed_client.post(
                f"/api/v1/projects/{project_id}/invites", json={"email": address, "role": "reader"}
            )
            assert (refused.status_code, refused.json()["code"]) == (422, "email_domain_not_allowed"), address
        # An existing account outside the list is shared with directly.
        added = await authed_client.post(
            f"/api/v1/projects/{project_id}/members", json={"email": seeded_user_2.email, "role": "reader"}
        )
        assert added.status_code == 201, added.text
        # An invite made before the list existed still works.
        async with _anonymous(app) as visitor:
            joined = await visitor.post(
                "/api/v1/join", json={"token": earlier, "displayName": "Earlier", "password": "a long password"}
            )
            assert joined.status_code == 200, joined.text
        # Administrators create accounts for any address.
        async with session_factory() as session:
            await SqlAlchemyUserRepository(session).set_admin(seeded_user.id, True)
        created = await authed_client.post(
            "/api/v1/admin/users", json={"email": "guest@example.org", "displayName": "Guest"}
        )
        assert created.status_code == 201, created.text
    finally:
        monkeypatch.delenv("ACCOUNT_EMAIL_DOMAINS")
        get_settings.cache_clear()
    assert (await authed_client.get(f"/api/v1/projects/{project_id}/members")).json()["inviteDomains"] == []
