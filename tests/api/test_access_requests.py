"""Access requests (issue #355): the public page's form, and the administrators who decide."""

from __future__ import annotations

import logging
import uuid

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select

from api.core.request_logging import PrivateQueryFilter
from api.core.settings import get_settings
from api.domain.models import User
from api.infrastructure.db.models import AccessRequestRecord
from api.infrastructure.db.user_repository import SqlAlchemyUserRepository
from api.presentation.routers import access_requests as access_router

CSRF = {"X-Requested-With": "XMLHttpRequest"}
URL = "/api/v1/access-requests"


@pytest.fixture(autouse=True)
def _no_answer_floor(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(access_router, "ANSWER_AFTER_S", 0.0)


@pytest.fixture
def settings_env(monkeypatch: pytest.MonkeyPatch):
    """`settings_env(NAME="value", ...)`: the API reads these settings for the rest of the test."""

    def apply(**values: str) -> None:
        for name, value in values.items():
            monkeypatch.setenv(name, value)
        get_settings.cache_clear()

    yield apply
    get_settings.cache_clear()


def _visitor(app) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver", headers=CSRF)


def _form(email: str = "jana.novakova@mail.muni.cz", **extra: object) -> dict[str, object]:
    return {"displayName": "Jana Nováková", "email": email, "note": "Skripta k předmětu PA194", **extra}


async def _rows(session_factory) -> list[AccessRequestRecord]:
    async with session_factory() as session:
        return list(await session.scalars(select(AccessRequestRecord).order_by(AccessRequestRecord.created_at)))


async def _make_admin(session_factory, user: User) -> None:
    async with session_factory() as session:
        await SqlAlchemyUserRepository(session).set_admin(user.id, True)


async def test_every_outcome_gets_the_same_answer(app, session_factory, seeded_user: User, settings_env) -> None:
    settings_env(ACCOUNT_EMAIL_DOMAINS="muni.cz")
    async with _visitor(app) as visitor:
        answers = [
            await visitor.post(URL, json=_form()),  # stored
            await visitor.post(URL, json=_form(" Jana.Novakova@MAIL.muni.cz ")),  # already waiting
            await visitor.post(URL, json=_form("someone@evilmuni.cz")),  # domain not admitted
            await visitor.post(URL, json=_form(seeded_user.email)),  # an account exists
            await visitor.post(URL, json=_form("robot@muni.cz", website="https://spam.example")),  # the trap
        ]
        settings_env(ACCOUNT_EMAIL_DOMAINS="", ACCESS_REQUESTS="off")
        answers.append(await visitor.post(URL, json=_form("later@muni.cz")))  # switched off
        settings_env(ACCESS_REQUESTS="on", ACCESS_REQUEST_MAX_PENDING="1")
        answers.append(await visitor.post(URL, json=_form("one.too.many@muni.cz")))  # table full
    assert {(a.status_code, a.content, a.headers.get("content-type")) for a in answers} == {(202, b"", None)}
    rows = await _rows(session_factory)
    assert [(r.email, r.display_name, r.note, r.status) for r in rows] == [
        ("jana.novakova@mail.muni.cz", "Jana Nováková", "Skripta k předmětu PA194", "new")
    ]


async def test_the_form_is_checked_and_never_echoed(app, session_factory) -> None:
    secret = "secret.person@muni.cz"
    bad_bodies = [
        {"email": secret},  # no name
        _form(secret, displayName="   "),
        _form("not an address"),
        _form(secret, displayName="x" * 201),
        _form(secret, note="n" * 501),
        _form(secret, displayName="Line\nbreak"),
        _form(secret, note="a b"),
        _form(secret, displayName="Ev‮il"),  # a right-to-left override
        _form(secret, displayName="Bell\x07"),
        _form(secret, status="approved"),  # mass assignment
        _form(secret, id=str(uuid.uuid4())),
        _form(secret, userId=str(uuid.uuid4())),
    ]
    async with _visitor(app) as visitor:
        for body in bad_bodies:
            refused = await visitor.post(URL, json=body)
            assert refused.status_code == 422, body
            assert secret not in refused.text and "PA194" not in refused.text, refused.text
        assert (await visitor.post(URL, content=b"{not json", headers={"Content-Type": "application/json"})).status_code == 422
    assert await _rows(session_factory) == []


async def test_texts_are_one_tidy_line(app, session_factory) -> None:
    async with _visitor(app) as visitor:
        stored = await visitor.post(
            URL, json=_form(displayName="  Jana \t Nováková  ", note="  <script>alert(1)</script>  ")
        )
        assert stored.status_code == 202
        await visitor.post(URL, json=_form("blank.note@muni.cz", note="   "))
    rows = await _rows(session_factory)
    assert [(r.display_name, r.note) for r in rows] == [
        ("Jana Nováková", "<script>alert(1)</script>"),  # stored as text; rendered as text
        ("Jana Nováková", None),
    ]


async def test_the_form_needs_the_csrf_header(app, session_factory) -> None:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as bare:
        refused = await bare.post(URL, json=_form())
    assert refused.status_code == 403
    assert await _rows(session_factory) == []


async def test_nothing_sent_reaches_a_log_line(app, caplog: pytest.LogCaptureFixture) -> None:
    # INFO: the level the API logs at (a database driver's DEBUG lines carry every statement).
    caplog.set_level(logging.INFO)
    async with _visitor(app) as visitor:
        await visitor.post(URL, json=_form("log.check@muni.cz", note="private words"))
        await visitor.post(URL, json=_form("log.check@muni.cz", displayName="Bad\nName"))
    text = "\n".join(record.getMessage() for record in caplog.records)
    assert "log.check" not in text and "private words" not in text and "Nováková" not in text


def test_the_access_log_drops_the_forms_query_string() -> None:
    record = logging.LogRecord(
        "uvicorn.access", logging.INFO, __file__, 1, '%s - "%s %s HTTP/%s" %d',
        ("10.0.0.1:1", "POST", "/api/v1/access-requests?email=a@muni.cz", "1.1", 202), None,
    )
    assert PrivateQueryFilter().filter(record)
    assert "muni.cz" not in record.getMessage()
    other = logging.LogRecord(
        "uvicorn.access", logging.INFO, __file__, 1, '%s - "%s %s HTTP/%s" %d',
        ("10.0.0.1:1", "GET", "/api/v1/projects?limit=5", "1.1", 200), None,
    )
    PrivateQueryFilter().filter(other)
    assert "limit=5" in other.getMessage()


async def test_a_client_request_id_must_look_like_one(client: AsyncClient) -> None:
    for offered in ("x" * 65, "a b", "id\twith tab", "jana@muni.cz"):
        echoed = (await client.get("/api/v1/health", headers={"X-Request-Id": offered})).headers["X-Request-Id"]
        assert echoed != offered and uuid.UUID(echoed).version == 4


async def test_administrators_approve_dismiss_and_delete(
    app, authed_client: AsyncClient, session_factory, seeded_user: User, seeded_user_2: User, client_for
) -> None:
    async with _visitor(app) as visitor:
        for email in ("first@muni.cz", "second@muni.cz", "third@muni.cz", seeded_user_2.email.upper()):
            await visitor.post(URL, json=_form(email))
    # The last one did not count: that address has an account.
    member, _ = await client_for("member@example.com")
    assert (await member.get("/api/v1/admin/access-requests")).json()["code"] == "not_admin"
    async with _visitor(app) as visitor:
        assert (await visitor.get("/api/v1/admin/access-requests")).status_code == 401

    await _make_admin(session_factory, seeded_user)
    listing = (await authed_client.get("/api/v1/admin/access-requests")).json()
    assert listing["newCount"] == 3
    by_email = {item["email"]: item for item in listing["items"]}
    assert [item["email"] for item in listing["items"]] == ["third@muni.cz", "second@muni.cz", "first@muni.cz"]

    approved = await authed_client.post(f"/api/v1/admin/access-requests/{by_email['first@muni.cz']['id']}/approve")
    assert approved.status_code == 200, approved.text
    body = approved.json()
    assert body["accountExisted"] is False and body["account"]["email"] == "first@muni.cz"
    assert body["account"]["displayName"] == "Jana Nováková"
    assert body["request"]["status"] == "approved" and body["request"]["userId"] == body["account"]["id"]
    assert body["request"]["decidedBy"] == str(seeded_user.id)
    async with _visitor(app) as holder:
        joined = await holder.post("/api/v1/join", json={"token": body["link"]["token"], "password": "a long password"})
        assert joined.status_code == 200, joined.text
    again = await authed_client.post(f"/api/v1/admin/access-requests/{by_email['first@muni.cz']['id']}/approve")
    assert (again.status_code, again.json()["code"]) == (409, "access_request_decided")
    kept = await authed_client.delete(f"/api/v1/admin/access-requests/{by_email['first@muni.cz']['id']}")
    assert (kept.status_code, kept.json()["code"]) == (409, "access_request_approved")

    # Meanwhile the second address got an account: the approval says so instead of failing.
    await client_for("second@muni.cz")
    existed = (await authed_client.post(f"/api/v1/admin/access-requests/{by_email['second@muni.cz']['id']}/approve")).json()
    assert existed["accountExisted"] is True and existed["link"] is None
    assert existed["account"]["email"] == "second@muni.cz"

    third = by_email["third@muni.cz"]["id"]
    dismissed = (await authed_client.post(f"/api/v1/admin/access-requests/{third}/dismiss")).json()
    assert (dismissed["status"], dismissed["decidedBy"]) == ("dismissed", str(seeded_user.id))
    twice = await authed_client.post(f"/api/v1/admin/access-requests/{third}/dismiss")
    assert (twice.status_code, twice.json()["code"]) == (409, "access_request_decided")
    # A dismissed address may ask again; the new request is new.
    async with _visitor(app) as visitor:
        await visitor.post(URL, json=_form("third@muni.cz"))
    assert (await authed_client.get("/api/v1/admin/access-requests")).json()["newCount"] == 1
    assert (await authed_client.delete(f"/api/v1/admin/access-requests/{third}")).status_code == 204
    gone = await authed_client.delete(f"/api/v1/admin/access-requests/{third}")
    assert (gone.status_code, gone.json()["code"]) == (404, "access_request_not_found")
    async with session_factory() as session:
        assert await session.scalar(select(func.count()).select_from(AccessRequestRecord)) == 3


async def test_a_dismissed_request_can_still_be_approved(app, authed_client: AsyncClient, session_factory, seeded_user: User) -> None:
    async with _visitor(app) as visitor:
        await visitor.post(URL, json=_form("changed.mind@muni.cz"))
    await _make_admin(session_factory, seeded_user)
    request_id = (await authed_client.get("/api/v1/admin/access-requests")).json()["items"][0]["id"]
    await authed_client.post(f"/api/v1/admin/access-requests/{request_id}/dismiss")
    approved = (await authed_client.post(f"/api/v1/admin/access-requests/{request_id}/approve")).json()
    assert approved["request"]["status"] == "approved" and approved["link"]["token"]


async def test_the_answer_takes_the_same_time(app, seeded_user: User, monkeypatch: pytest.MonkeyPatch) -> None:
    import time

    monkeypatch.setattr(access_router, "ANSWER_AFTER_S", 0.2)
    async with _visitor(app) as visitor:
        for email in ("timed@muni.cz", seeded_user.email):
            started = time.monotonic()
            await visitor.post(URL, json=_form(email))
            assert time.monotonic() - started >= 0.2
