"""How much of each section's history is kept: `SECTION_HISTORY_KEEP` (issue #364)."""
from __future__ import annotations

import hashlib
import uuid
from datetime import timedelta

import pytest
from httpx import AsyncClient
from pydantic import ValidationError
from sqlalchemy import select

import api.scripts.history as history_cli
from api.core.settings import Settings, get_settings
from api.infrastructure.db.models import SectionVersionRecord
from tests.api.test_revisions import BODY, _setup


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _url(project_id: str, node_id: str, tail: str = "") -> str:
    return f"/api/v1/projects/{project_id}/outline/{node_id}{tail}"


async def _history(client: AsyncClient, project_id: str, node_id: str) -> list[dict]:
    return (await client.get(_url(project_id, node_id, "/versions"))).json()["items"]


async def _save(client: AsyncClient, project_id: str, node_id: str, text: str) -> None:
    # No edit session: every save is a version of its own.
    response = await client.patch(_url(project_id, node_id), json={"contentMarkdown": text})
    assert response.status_code == 200, response.text


async def _mark_as_run(session_factory, node_id: str, text: str) -> None:
    """Turn the version holding `text` into what a run wrote (as an import would have)."""
    async with session_factory() as session:
        row = (
            await session.execute(
                select(SectionVersionRecord).where(
                    SectionVersionRecord.node_id == uuid.UUID(node_id),
                    SectionVersionRecord.content_markdown == text,
                )
            )
        ).scalar_one()
        row.kind, row.run_id = "run", uuid.uuid4()
        await session.commit()


@pytest.fixture
def keep(monkeypatch):
    def set_keep(value: int) -> None:
        monkeypatch.setattr(get_settings(), "section_history_keep", value)

    return set_keep


async def test_zero_keeps_every_version(authed_client: AsyncClient, keep) -> None:
    keep(0)
    project_id, node_id = await _setup(authed_client)
    for i in range(9):
        await _save(authed_client, project_id, node_id, f"{BODY} v{i}")
    assert len(await _history(authed_client, project_id, node_id)) == 10


async def test_n_keeps_the_newest_plus_the_run_and_lowering_prunes_on_the_next_write(
    authed_client: AsyncClient, session_factory, keep
) -> None:
    keep(0)
    project_id, node_id = await _setup(authed_client, content="The run's text.")
    await _mark_as_run(session_factory, node_id, "The run's text.")
    for i in range(9):
        await _save(authed_client, project_id, node_id, f"Edit {i}.")
    assert len(await _history(authed_client, project_id, node_id)) == 10

    keep(3)
    await _save(authed_client, project_id, node_id, "Edit 9.")
    items = await _history(authed_client, project_id, node_id)
    texts = [
        (await authed_client.get(_url(project_id, node_id, f"/versions/{i['id']}"))).json()["contentMarkdown"]
        for i in items
    ]
    assert texts == ["Edit 9.", "Edit 8.", "Edit 7.", "The run's text."]
    assert items[0]["current"] and items[-1]["kind"] == "run"


async def test_the_housekeeping_command_applies_a_lowered_n_to_every_section(
    authed_client: AsyncClient, session_factory, keep, monkeypatch
) -> None:
    keep(0)
    first = await _setup(authed_client)
    second = await _setup(authed_client)
    for i in range(5):
        await _save(authed_client, *first, f"First {i}.")
    for i in range(2):
        await _save(authed_client, *second, f"Second {i}.")

    keep(2)
    monkeypatch.setattr(history_cli, "get_sessionmaker", lambda: session_factory)
    assert await history_cli.prune(2) == (2, 5)  # six versions to two, three to two
    assert [i["current"] for i in await _history(authed_client, *first)] == [True, False]
    # Sections do not affect each other: the second had three versions, now two.
    assert len(await _history(authed_client, *second)) == 2
    first_texts = [
        (await authed_client.get(_url(*first, f"/versions/{i['id']}"))).json()["contentMarkdown"]
        for i in await _history(authed_client, *first)
    ]
    assert first_texts == ["First 4.", "First 3."]


async def test_the_current_text_is_kept_even_when_it_is_old(
    authed_client: AsyncClient, session_factory, keep
) -> None:
    """A version holding the current text survives, whatever N is."""
    keep(0)
    project_id, node_id = await _setup(authed_client)
    for i in range(4):
        await _save(authed_client, project_id, node_id, f"{BODY} v{i}")
    # The current text's version is pushed back in time (a write that recorded nothing came after).
    async with session_factory() as session:
        rows = (
            await session.execute(select(SectionVersionRecord).where(SectionVersionRecord.node_id == uuid.UUID(node_id)))
        ).scalars().all()
        newest = max(rows, key=lambda r: r.created_at)
        newest.created_at = newest.created_at - timedelta(days=1)
        newest.updated_at = newest.created_at
        await session.commit()
    from api.application.section_history import prune_history
    from api.infrastructure.db.outline_repository import SqlAlchemyOutlineRepository

    async with session_factory() as session:
        deleted = await prune_history(SqlAlchemyOutlineRepository(session), uuid.UUID(node_id), f"{BODY} v3", 1)
        await session.commit()
    assert deleted == 3
    items = await _history(authed_client, project_id, node_id)
    assert len(items) == 2 and any(i["current"] for i in items)


async def test_restoring_a_version_about_to_be_pruned_works(authed_client: AsyncClient, keep) -> None:
    keep(0)
    project_id, node_id = await _setup(authed_client)
    for i in range(4):
        await _save(authed_client, project_id, node_id, f"{BODY} v{i}")
    oldest = (await _history(authed_client, project_id, node_id))[-1]

    keep(2)
    restored = await authed_client.post(
        _url(project_id, node_id, f"/versions/{oldest['id']}/restore"),
        json={"expectedContentHash": _sha(f"{BODY} v3")},
    )
    assert restored.status_code == 200 and restored.json()["contentMarkdown"] == BODY
    items = await _history(authed_client, project_id, node_id)
    assert [i["kind"] for i in items] == ["restore", "edit"] and items[0]["current"]


def test_a_negative_or_non_numeric_value_refuses_to_start(monkeypatch) -> None:
    monkeypatch.setenv("AUTH_JWT_SECRET", "x" * 64)
    for value in ("-1", "forever"):
        monkeypatch.setenv("SECTION_HISTORY_KEEP", value)
        with pytest.raises(ValidationError, match="SECTION_HISTORY_KEEP"):
            Settings()


def test_the_housekeeping_command_does_nothing_when_everything_is_kept(keep, capsys) -> None:
    keep(0)
    assert history_cli.main(["prune"]) == 0
    assert "nothing to prune" in capsys.readouterr().out


async def _rounds(session_factory, project_id: str, node_id: str, run_id: uuid.UUID | None, *, live: bool,
                  at) -> None:
    from api.infrastructure.db.models import NodeReviewRoundRecord

    async with session_factory() as session:
        session.add(NodeReviewRoundRecord(
            id=uuid.uuid4(), project_id=uuid.UUID(project_id), node_id=uuid.UUID(node_id), run_id=run_id,
            round=1, before_markdown="draft", after_markdown="after", created_at=at,
            deleted_at=None if live else at,
        ))
        await session.commit()


async def _round_runs(session_factory, node_id: str) -> set:
    from api.infrastructure.db.models import NodeReviewRoundRecord

    async with session_factory() as session:
        return set(
            (await session.execute(
                select(NodeReviewRoundRecord.run_id).where(NodeReviewRoundRecord.node_id == uuid.UUID(node_id))
            )).scalars().all()
        )


async def test_review_rounds_go_with_their_run_version_and_the_live_review_stays(
    authed_client: AsyncClient, session_factory, keep
) -> None:
    from datetime import datetime, timezone

    keep(0)
    project_id, node_id = await _setup(authed_client, content="Run A text.")
    await _mark_as_run(session_factory, node_id, "Run A text.")
    run_a = (await _history(authed_client, project_id, node_id))[0]["runId"]
    await _save(authed_client, project_id, node_id, "Run B text.")
    await _mark_as_run(session_factory, node_id, "Run B text.")
    run_b = (await _history(authed_client, project_id, node_id))[0]["runId"]
    old = datetime(2026, 1, 1, tzinfo=timezone.utc)
    await _rounds(session_factory, project_id, node_id, uuid.UUID(run_a), live=False, at=old)  # replaced
    await _rounds(session_factory, project_id, node_id, uuid.UUID(run_b), live=True, at=old)   # live review
    await _rounds(session_factory, project_id, node_id, None, live=False, at=old)  # before history

    # N large: nothing is pruned, and no round goes either.
    keep(50)
    await _save(authed_client, project_id, node_id, "Edit 1.")
    assert await _round_runs(session_factory, node_id) == {uuid.UUID(run_a), uuid.UUID(run_b), None}

    # N = 1: run A's version goes with its replaced rounds and the orphan older than every kept
    # version; run B (newest run) and the live review stay.
    keep(1)
    await _save(authed_client, project_id, node_id, "Edit 2.")
    items = await _history(authed_client, project_id, node_id)
    # Run B's live review is listed with its version (its draft and round).
    assert [(i["kind"], i["runId"]) for i in items] == [
        ("edit", None), ("run", run_b), ("review", run_b), ("draft", run_b)
    ]
    assert await _round_runs(session_factory, node_id) == {uuid.UUID(run_b)}


async def test_one_editing_session_never_prunes_its_own_version_and_a_refused_save_prunes_nothing(
    authed_client: AsyncClient, keep
) -> None:
    keep(0)
    project_id, node_id = await _setup(authed_client)
    for i in range(3):
        await _save(authed_client, project_id, node_id, f"{BODY} v{i}")
    keep(1)
    url = _url(project_id, node_id)
    refused = await authed_client.patch(url, json={"contentMarkdown": "x", "expectedContentHash": _sha("nope")})
    assert refused.status_code == 409
    assert len(await _history(authed_client, project_id, node_id)) == 4
    for suffix in (" a", " ab", " abc"):
        response = await authed_client.patch(url, json={"contentMarkdown": BODY + suffix, "editSession": "tab"})
        assert response.status_code == 200
    items = await _history(authed_client, project_id, node_id)
    assert len(items) == 1 and items[0]["current"]
    text = (await authed_client.get(_url(project_id, node_id, f"/versions/{items[0]['id']}"))).json()
    assert text["contentMarkdown"] == BODY + " abc"
