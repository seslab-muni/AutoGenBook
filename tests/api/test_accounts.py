"""Accounts without mail (issue #348): administrators list, create, deactivate and reactivate
accounts and hand out one-time password links; the link's holder sets a password on `/join`."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import update

from api.domain.models import User
from api.infrastructure.db.models import AccountTokenRecord
from api.infrastructure.db.user_repository import SqlAlchemyUserRepository
from api.scripts import users as users_script

CSRF = {"X-Requested-With": "XMLHttpRequest"}


async def _make_admin(session_factory, user: User) -> None:
    async with session_factory() as session:
        await SqlAlchemyUserRepository(session).set_admin(user.id, True)


def _anonymous(app) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver", headers=CSRF)


async def test_only_administrators_reach_the_accounts_screen(
    authed_client: AsyncClient, session_factory, seeded_user: User
) -> None:
    refused = await authed_client.get("/api/v1/admin/users")
    assert (refused.status_code, refused.json()["code"]) == (403, "not_admin")
    assert (await authed_client.get("/api/v1/auth/me")).json()["isAdmin"] is False
    await _make_admin(session_factory, seeded_user)
    assert (await authed_client.get("/api/v1/auth/me")).json()["isAdmin"] is True
    listing = (await authed_client.get("/api/v1/admin/users")).json()["items"]
    assert [(a["email"], a["isAdmin"], a["hasLlmKey"]) for a in listing if a["email"] == seeded_user.email] == [
        (seeded_user.email, True, False)
    ]
    # Never the key, nor its last four characters.
    assert all(set(a) == {"id", "email", "displayName", "isActive", "isAdmin", "hasLlmKey", "ownedProjects", "createdAt"} for a in listing)


async def test_a_new_account_sets_its_password_through_a_one_time_link(
    app, authed_client: AsyncClient, session_factory, seeded_user: User
) -> None:
    await _make_admin(session_factory, seeded_user)
    created = await authed_client.post(
        "/api/v1/admin/users",
        json={"email": " New.Person@Example.org ", "displayName": "A Person With A Rather Long Name"},
    )
    assert created.status_code == 201, created.text
    body = created.json()
    assert (body["account"]["email"], body["account"]["isActive"], body["account"]["ownedProjects"]) == (
        "new.person@example.org", True, 0
    )
    token = body["link"]["token"]
    duplicate = await authed_client.post(
        "/api/v1/admin/users", json={"email": "new.person@example.org", "displayName": "Again"}
    )
    assert (duplicate.status_code, duplicate.json()["code"]) == (409, "account_exists")

    async with _anonymous(app) as visitor:
        info = await visitor.post("/api/v1/join/lookup", json={"token": token})
        assert info.json() == {
            "kind": "password", "email": "new.person@example.org", "accountExists": True,
            "projectTitle": None, "role": None,
        }
        # No password works before the link sets one.
        assert (await visitor.post("/api/v1/auth/login", json={"email": "new.person@example.org", "password": "x" * 12})).status_code == 401
        short = await visitor.post("/api/v1/join", json={"token": token, "password": "short"})
        assert (short.status_code, short.json()["code"]) == (422, "password_too_short")
        joined = await visitor.post("/api/v1/join", json={"token": token, "password": "a good long password"})
        assert joined.status_code == 200, joined.text
        assert joined.json()["user"]["email"] == "new.person@example.org"
        assert (await visitor.get("/api/v1/auth/me")).status_code == 200  # signed in
        again = await visitor.post("/api/v1/join", json={"token": token, "password": "another long password"})
        assert (again.status_code, again.json()["code"]) == (404, "link_invalid")
        lookup_again = await visitor.post("/api/v1/join/lookup", json={"token": token})
        assert lookup_again.status_code == 404
    assert (await authed_client.post(
        "/api/v1/auth/login", json={"email": "new.person@example.org", "password": "a good long password"}
    )).status_code == 200


async def test_a_join_refusal_never_echoes_the_password(app) -> None:
    async with _anonymous(app) as visitor:
        response = await visitor.post("/api/v1/join", json={"token": "x" * 20, "password": "s3cret-value", "extra": 1})
    assert response.status_code == 422
    assert "s3cret-value" not in response.text


async def test_deactivation_ends_sessions_and_links_and_a_new_link_replaces_the_old(
    app, authed_client: AsyncClient, authed_client_2: AsyncClient, session_factory, seeded_user: User, seeded_user_2: User
) -> None:
    await _make_admin(session_factory, seeded_user)
    own = await authed_client.patch(f"/api/v1/admin/users/{seeded_user.id}", json={"isActive": False})
    assert (own.status_code, own.json()["code"]) == (422, "cannot_deactivate_self")

    first = (await authed_client.post(f"/api/v1/admin/users/{seeded_user_2.id}/password-link")).json()["token"]
    second = (await authed_client.post(f"/api/v1/admin/users/{seeded_user_2.id}/password-link")).json()["token"]
    async with _anonymous(app) as visitor:
        assert (await visitor.post("/api/v1/join/lookup", json={"token": first})).status_code == 404
        assert (await visitor.post("/api/v1/join/lookup", json={"token": second})).status_code == 200

    off = await authed_client.patch(f"/api/v1/admin/users/{seeded_user_2.id}", json={"isActive": False})
    assert (off.status_code, off.json()["isActive"]) == (200, False)
    assert (await authed_client_2.get("/api/v1/auth/me")).status_code == 401
    async with _anonymous(app) as visitor:
        assert (await visitor.post("/api/v1/join/lookup", json={"token": second})).status_code == 404
    refused = await authed_client.post(f"/api/v1/admin/users/{seeded_user_2.id}/password-link")
    assert (refused.status_code, refused.json()["code"]) == (422, "inactive_user")
    on = await authed_client.patch(f"/api/v1/admin/users/{seeded_user_2.id}", json={"isActive": True})
    assert on.json()["isActive"] is True
    missing = await authed_client.patch(f"/api/v1/admin/users/{uuid.uuid4()}", json={"isActive": True})
    assert (missing.status_code, missing.json()["code"]) == (404, "user_not_found")


async def test_using_a_password_link_signs_the_account_out_elsewhere_and_expired_links_fail(
    app, authed_client: AsyncClient, authed_client_2: AsyncClient, session_factory, seeded_user: User, seeded_user_2: User
) -> None:
    await _make_admin(session_factory, seeded_user)
    token = (await authed_client.post(f"/api/v1/admin/users/{seeded_user_2.id}/password-link")).json()["token"]
    async with _anonymous(app) as visitor:
        assert (await visitor.post("/api/v1/join", json={"token": token, "password": "brand new password"})).status_code == 200
    assert (await authed_client_2.get("/api/v1/auth/me")).status_code == 401

    stale = (await authed_client.post(f"/api/v1/admin/users/{seeded_user_2.id}/password-link")).json()["token"]
    async with session_factory() as session:
        await session.execute(
            update(AccountTokenRecord).values(expires_at=datetime.now(timezone.utc) - timedelta(minutes=1))
        )
        await session.commit()
    async with _anonymous(app) as visitor:
        expired = await visitor.post("/api/v1/join", json={"token": stale, "password": "brand new password 2"})
    assert (expired.status_code, expired.json()["code"]) == (404, "link_invalid")


async def test_the_cli_grants_and_takes_administrator_rights(
    session_factory, seeded_user: User, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    monkeypatch.setattr(users_script, "get_sessionmaker", lambda: session_factory)
    await users_script._set_admin(seeded_user.email, True)
    async with session_factory() as session:
        assert (await SqlAlchemyUserRepository(session).get_by_id(seeded_user.id)).is_admin
    await users_script._list_users()
    assert "active,admin" in capsys.readouterr().out
    await users_script._set_admin(seeded_user.email, False)
    async with session_factory() as session:
        assert not (await SqlAlchemyUserRepository(session).get_by_id(seeded_user.id)).is_admin
    with pytest.raises(SystemExit):
        await users_script._set_admin("nobody@example.com", True)


async def test_every_unusable_link_answers_the_same(
    app, authed_client: AsyncClient, session_factory, seeded_user: User, seeded_user_2: User
) -> None:
    """Unknown, expired, replaced and used tokens cannot be told apart from the answer."""
    await _make_admin(session_factory, seeded_user)
    link = lambda: authed_client.post(f"/api/v1/admin/users/{seeded_user_2.id}/password-link")  # noqa: E731
    replaced = (await link()).json()["token"]
    used = (await link()).json()["token"]
    async with _anonymous(app) as visitor:
        assert (await visitor.post("/api/v1/join", json={"token": used, "password": "a long password!"})).status_code == 200
    expired = (await link()).json()["token"]
    async with session_factory() as session:
        await session.execute(
            update(AccountTokenRecord)
            .where(AccountTokenRecord.used_at.is_(None))
            .values(expires_at=datetime.now(timezone.utc) - timedelta(seconds=1))
        )
        await session.commit()

    answers = set()
    async with _anonymous(app) as visitor:
        for token in ("never-issued-" + "x" * 30, replaced, used, expired):
            for path, body in (
                ("/api/v1/join/lookup", {"token": token}),
                ("/api/v1/join", {"token": token, "password": "another long one"}),
            ):
                response = await visitor.post(path, json=body)
                problem = {k: v for k, v in response.json().items() if k != "instance"}
                answers.add((path, response.status_code, tuple(sorted(problem.items()))))
    assert len(answers) == 2  # one answer per route
    assert {a[1] for a in answers} == {404}


async def test_reactivating_does_not_bring_old_sessions_back(
    authed_client: AsyncClient, authed_client_2: AsyncClient, session_factory, seeded_user: User, seeded_user_2: User
) -> None:
    await _make_admin(session_factory, seeded_user)
    await authed_client.patch(f"/api/v1/admin/users/{seeded_user_2.id}", json={"isActive": False})
    await authed_client.patch(f"/api/v1/admin/users/{seeded_user_2.id}", json={"isActive": True})
    assert (await authed_client_2.get("/api/v1/auth/me")).status_code == 401


async def test_non_admins_and_anonymous_callers_reach_no_admin_route(
    app, authed_client: AsyncClient, seeded_user_2: User
) -> None:
    calls = [
        ("GET", "/api/v1/admin/users", None),
        ("POST", "/api/v1/admin/users", {"email": "x@example.org", "displayName": "X"}),
        ("PATCH", f"/api/v1/admin/users/{seeded_user_2.id}", {"isActive": False}),
        ("POST", f"/api/v1/admin/users/{seeded_user_2.id}/password-link", None),
    ]
    async with _anonymous(app) as visitor:
        for method, path, body in calls:
            refused = await authed_client.request(method, path, json=body)
            assert (refused.status_code, refused.json()["code"]) == (403, "not_admin"), path
            assert (await visitor.request(method, path, json=body)).status_code == 401, path


async def test_the_api_cannot_grant_admin_rights_and_checks_its_input(
    authed_client: AsyncClient, session_factory, seeded_user: User, seeded_user_2: User
) -> None:
    await _make_admin(session_factory, seeded_user)
    grant = await authed_client.patch(f"/api/v1/admin/users/{seeded_user_2.id}", json={"isActive": True, "isAdmin": True})
    assert grant.status_code == 422
    for body in ({"email": "not-an-address", "displayName": "X"}, {"email": "a@example.org", "displayName": "   "}):
        assert (await authed_client.post("/api/v1/admin/users", json=body)).status_code == 422


async def test_join_needs_the_csrf_header_and_a_password(app, authed_client: AsyncClient, session_factory, seeded_user: User, seeded_user_2: User) -> None:
    await _make_admin(session_factory, seeded_user)
    token = (await authed_client.post(f"/api/v1/admin/users/{seeded_user_2.id}/password-link")).json()["token"]
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as bare:
        assert (await bare.post("/api/v1/join", json={"token": token, "password": "a long password!"})).status_code == 403
    async with _anonymous(app) as visitor:
        missing = await visitor.post("/api/v1/join", json={"token": token})
        assert (missing.status_code, missing.json()["code"]) == (422, "password_required")
        # Still usable after that refusal.
        assert (await visitor.post("/api/v1/join/lookup", json={"token": token})).status_code == 200


async def test_a_link_is_spent_once_and_cli_deactivation_revokes_it(
    app, authed_client: AsyncClient, session_factory, seeded_user: User, seeded_user_2: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    from api.infrastructure.db.account_token_repository import SqlAlchemyAccountTokenRepository
    from api.application.accounts import token_hash

    await _make_admin(session_factory, seeded_user)
    token = (await authed_client.post(f"/api/v1/admin/users/{seeded_user_2.id}/password-link")).json()["token"]
    async with session_factory() as session:
        repo = SqlAlchemyAccountTokenRepository(session)
        link = await repo.by_hash(token_hash(token))
        assert await repo.mark_used(link.id) is True
        assert await repo.mark_used(link.id) is False

    token = (await authed_client.post(f"/api/v1/admin/users/{seeded_user_2.id}/password-link")).json()["token"]
    monkeypatch.setattr(users_script, "get_sessionmaker", lambda: session_factory)
    await users_script._set_active(seeded_user_2.email, False)
    await users_script._set_active(seeded_user_2.email, True)
    async with _anonymous(app) as visitor:
        assert (await visitor.post("/api/v1/join/lookup", json={"token": token})).status_code == 404
