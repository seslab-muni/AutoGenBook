"""Search in the book (issue #292): the worker's passage index and
`POST /projects/{id}/search`."""

from __future__ import annotations

import functools
import json
import os
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest
from cryptography.fernet import Fernet
from httpx import AsyncClient
from sqlalchemy import select, text, update

import api.application.book_search as book_search
from tests.api.conftest import share
from api.application.book_search import BookIndexer, IndexCache, get_index_cache, locate, utf16_offset
from api.core.settings import Settings, get_settings
from api.infrastructure.db.models import (
    BookIndexStateRecord,
    BookPassageRecord,
    BookPassageVectorRecord,
    OutlineNodeRecord,
)
from engine.retrieval.book import BookSearch

ENV = {
    "AUTOGENBOOK_LLM_BASE_URL": "http://fake.local/v1",
    "OPENROUTER_API_KEY": "sk-deployment-test-key",
    "OPENROUTER_PRICING_DISABLE": "1",
    "OPENROUTER_MAX_RETRIES": "0",
    "AUTOGENBOOK_LLM_RETRY_BUDGET_S": "0",
}

QUEUES = (
    "Čekání ve frontě 🙂 je součástí zážitku ze služby. Dlouhé čekání snižuje spokojenost zákazníků, "
    "kteří pak odcházejí ke konkurenci a příště už do hotelu nepřijedou, i když jinak byli spokojení.\n\n"
    "Provozovatel proto řídí poptávku cenami a rezervacemi, aby fronty nebyly dlouhé ani ve špičce, "
    "a posouvá část hostů do hodin, kdy je recepce i restaurace méně vytížená."
)
STORAGE = "Služby nelze skladovat, protože vznikají v okamžiku spotřeby a volná kapacita propadá navždy."


@pytest.fixture(autouse=True)
def _cache(app) -> IndexCache:
    cache = IndexCache()
    app.dependency_overrides[get_index_cache] = lambda: cache
    return cache


@pytest.fixture
def any_similarity(monkeypatch: pytest.MonkeyPatch) -> None:
    """The fake LLM's hashed bag-of-words vectors sit far below the real model's
    similarity floor; take every meaning hit."""
    monkeypatch.setattr(book_search, "BookSearch", functools.partial(BookSearch, min_similarity=-1.0))


class Clock:
    def __init__(self) -> None:
        self.now = datetime.now(timezone.utc)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _indexer(session_factory, fake_llm, settings: Settings | None = None, clock: Clock | None = None) -> BookIndexer:
    return BookIndexer(
        session_factory.kw["bind"], session_factory, settings or get_settings(),
        env=ENV, clock=clock, transport=fake_llm.transport(),
    )


async def _later(indexer: BookIndexer, clock: Clock) -> None:
    """One tick, with the debounce elapsed."""
    clock.advance(3600)
    await indexer.tick()


async def _book(client: AsyncClient) -> tuple[str, dict[str, str]]:
    project = await client.post("/api/v1/projects", json={"title": "Služby", "topic": "Služby", "language": "cs"})
    assert project.status_code == 201, project.text
    project_id = project.json()["id"]
    outline = await client.put(
        f"/api/v1/projects/{project_id}/outline",
        json=[{"title": "Kapitola", "children": [{"title": "Fronty"}, {"title": "Kapacita"}]}],
    )
    assert outline.status_code == 200, outline.text
    nodes = {node["title"]: node["id"] for node in outline.json()["items"]}
    await _write(client, project_id, nodes["Fronty"], QUEUES)
    await _write(client, project_id, nodes["Kapacita"], STORAGE)
    return project_id, nodes


async def _write(client: AsyncClient, project_id: str, node_id: str, text: str) -> None:
    response = await client.patch(f"/api/v1/projects/{project_id}/outline/{node_id}", json={"contentMarkdown": text})
    assert response.status_code == 200, response.text


async def _search(client: AsyncClient, project_id: str, query: str, **body: Any) -> dict:
    response = await client.post(f"/api/v1/projects/{project_id}/search", json={"query": query, **body})
    assert response.status_code == 200, response.text
    return response.json()


async def _state(session_factory, project_id: str) -> BookIndexStateRecord | None:
    async with session_factory() as session:
        return await session.get(BookIndexStateRecord, uuid.UUID(project_id))


def _embedding_inputs(fake_llm) -> list[str]:
    return [text for call in fake_llm.calls if call.path.endswith("/embeddings") for text in call.body["input"]]


def _utf16_slice(text: str, start: int, end: int) -> str:
    return text.encode("utf-16-le")[start * 2 : end * 2].decode("utf-16-le")


async def test_search_finds_passages_by_words_and_meaning(
    authed_client: AsyncClient, session_factory, fake_llm, any_similarity: None
) -> None:
    project_id, nodes = await _book(authed_client)
    before = await _search(authed_client, project_id, "dlouhé fronty")
    assert before["results"] == [] and before["index"] == {"state": "building", "sections": 2, "indexed": 0}

    clock = Clock()
    await _later(_indexer(session_factory, fake_llm, clock=clock), clock)
    assert len(_embedding_inputs(fake_llm)) == 3  # two passages of "Fronty", one of "Kapacita"

    found = await _search(authed_client, project_id, "dlouhé čekání zákazníků")
    assert found["index"] == {"state": "ready", "sections": 2, "indexed": 2}
    top = found["results"][0]
    assert top["nodeId"] == nodes["Fronty"] and top["sectionNumber"] == "1.1" and top["title"] == "Fronty"
    # Every word, in some form ("zákazníků" - "zákazníků"), and the embeddings ranked it.
    assert top["match"] == "both" and top["snippet"].startswith("Čekání ve frontě")
    # UTF-16 offsets: the emoji is two code units, as in a JavaScript string.
    first_paragraph = QUEUES.split("\n\n")[0]
    assert (top["start"], top["end"]) == (0, len(first_paragraph.encode("utf-16-le")) // 2)
    second = next(r for r in found["results"] if r["nodeId"] == nodes["Fronty"] and r["start"] > 0)
    assert _utf16_slice(QUEUES, second["start"], second["end"]) == QUEUES.split("\n\n")[1]
    assert len(_embedding_inputs(fake_llm)) == 4  # the query: one request


async def test_short_query_asks_nothing(authed_client: AsyncClient, session_factory, fake_llm) -> None:
    project_id, _nodes = await _book(authed_client)
    clock = Clock()
    await _later(_indexer(session_factory, fake_llm, clock=clock), clock)
    calls = len(fake_llm.calls)
    assert (await _search(authed_client, project_id, " ab "))["results"] == []
    assert len(fake_llm.calls) == calls


async def test_only_changed_passages_are_embedded_again_and_hits_follow_the_text(
    authed_client: AsyncClient, session_factory, fake_llm, any_similarity: None
) -> None:
    project_id, nodes = await _book(authed_client)
    clock = Clock()
    indexer = _indexer(session_factory, fake_llm, clock=clock)
    await _later(indexer, clock)
    embedded = len(_embedding_inputs(fake_llm))

    # A new first paragraph moves the old ones; only it is new to the index.
    edited = "Nový úvodní odstavec o tom, jak hotel plánuje směny recepčních podle sezóny.\n\n" + QUEUES
    await _write(authed_client, project_id, nodes["Fronty"], edited)
    stale = await _search(authed_client, project_id, "dlouhé čekání zákazníků")
    assert stale["index"]["state"] == "building" and stale["index"]["indexed"] == 1
    # Still found, at the passage's new place in the edited text.
    hit = next(r for r in stale["results"] if r["nodeId"] == nodes["Fronty"])
    assert _utf16_slice(edited, hit["start"], hit["end"]).startswith("Čekání ve frontě")

    await _later(indexer, clock)
    assert len(_embedding_inputs(fake_llm)) - embedded == 2  # the query above, and the new paragraph
    fresh = await _search(authed_client, project_id, "směny recepčních")
    assert fresh["index"]["state"] == "ready"
    assert fresh["results"][0]["nodeId"] == nodes["Fronty"] and fresh["results"][0]["start"] == 0

    # A passage whose text is gone is dropped, not pointed at the wrong place.
    await _write(authed_client, project_id, nodes["Kapacita"], "Úplně jiný text o něčem jiném.")
    gone = await _search(authed_client, project_id, "služby nelze skladovat")
    assert all(r["nodeId"] != nodes["Kapacita"] for r in gone["results"])


async def test_deleted_sections_leave_the_index(
    authed_client: AsyncClient, session_factory, fake_llm, any_similarity: None
) -> None:
    project_id, nodes = await _book(authed_client)
    clock = Clock()
    indexer = _indexer(session_factory, fake_llm, clock=clock)
    await _later(indexer, clock)
    deleted = await authed_client.delete(f"/api/v1/projects/{project_id}/outline/{nodes['Kapacita']}")
    assert deleted.status_code == 204, deleted.text
    result = await _search(authed_client, project_id, "služby nelze skladovat")
    assert all(r["nodeId"] != nodes["Kapacita"] for r in result["results"])
    assert result["index"]["sections"] == 1
    async with session_factory() as session:
        # The delete is stamped by the database clock; SQLite's has whole seconds only.
        await session.execute(
            update(OutlineNodeRecord)
            .where(OutlineNodeRecord.id == uuid.UUID(nodes["Kapacita"]))
            .values(updated_at=datetime.now(timezone.utc) + timedelta(seconds=2))
        )
        await session.commit()
    await _later(indexer, clock)
    async with session_factory() as session:
        node_ids = set((await session.execute(select(BookPassageRecord.node_id))).scalars())
        digests = set((await session.execute(select(BookPassageVectorRecord.digest))).scalars())
        used = set((await session.execute(select(BookPassageRecord.digest))).scalars())
    assert node_ids == {uuid.UUID(nodes["Fronty"])}
    assert digests == used  # the deleted section's vectors are pruned


async def test_typing_is_debounced(authed_client: AsyncClient, session_factory, fake_llm) -> None:
    project_id, nodes = await _book(authed_client)
    settings = get_settings().model_copy(update={"book_index_quiet_s": 10.0, "book_index_max_delay_s": 60.0})
    clock = Clock()
    indexer = _indexer(session_factory, fake_llm, settings, clock)
    await indexer.tick()  # never indexed: at once
    version = (await _state(session_factory, project_id)).version
    assert version > 0

    await _write(authed_client, project_id, nodes["Kapacita"], STORAGE + " Druhá věta.")
    async with session_factory() as session:
        changed = _aware((await session.execute(
            select(OutlineNodeRecord.updated_at).where(OutlineNodeRecord.id == uuid.UUID(nodes["Kapacita"]))
        )).scalar_one())
        # The last check was just before the edit.
        await session.execute(update(BookIndexStateRecord).values(checked_at=changed - timedelta(seconds=1)))
        await session.commit()
    clock.now = changed + timedelta(seconds=5)
    await indexer.tick()
    assert (await _state(session_factory, project_id)).version == version  # still typing
    clock.now = changed + timedelta(seconds=11)
    await indexer.tick()
    assert (await _state(session_factory, project_id)).version > version  # quiet: indexed


async def test_an_index_that_falls_behind_is_caught_up_while_typing_goes_on(
    authed_client: AsyncClient, session_factory, fake_llm
) -> None:
    project_id, nodes = await _book(authed_client)
    settings = get_settings().model_copy(update={"book_index_quiet_s": 10.0, "book_index_max_delay_s": 60.0})
    clock = Clock()
    indexer = _indexer(session_factory, fake_llm, settings, clock)
    await indexer.tick()
    version = (await _state(session_factory, project_id)).version
    start = clock.now

    async def typing(at: float) -> None:  # the newest change is always a second old
        async with session_factory() as session:
            await session.execute(
                update(OutlineNodeRecord)
                .where(OutlineNodeRecord.id == uuid.UUID(nodes["Kapacita"]))
                .values(content_markdown=STORAGE + f" {at}", updated_at=start + timedelta(seconds=at - 1))
            )
            await session.commit()
        clock.now = start + timedelta(seconds=at)
        await indexer.tick()

    await typing(100)  # first seen behind: the delay counts from here
    await typing(130)
    assert (await _state(session_factory, project_id)).version == version
    await typing(161)
    state = await _state(session_factory, project_id)
    assert state.version > version and state.dirty_since is None


async def test_a_late_commit_is_caught_by_the_recheck(authed_client: AsyncClient, session_factory, fake_llm) -> None:
    project_id, nodes = await _book(authed_client)
    settings = get_settings().model_copy(update={"book_index_recheck_s": 300.0})
    clock = Clock()
    indexer = _indexer(session_factory, fake_llm, settings, clock)
    await indexer.tick()
    state = await _state(session_factory, project_id)
    version, indexed_through = state.version, _aware(state.indexed_through)
    # A change committed after the check, stamped no later than what the check saw.
    async with session_factory() as session:
        await session.execute(
            update(OutlineNodeRecord)
            .where(OutlineNodeRecord.id == uuid.UUID(nodes["Kapacita"]))
            .values(content_markdown=STORAGE + " Pozdě.", updated_at=indexed_through)
        )
        await session.commit()
    clock.now = indexed_through + timedelta(seconds=100)
    await indexer.tick()
    assert (await _state(session_factory, project_id)).version == version
    clock.now = indexed_through + timedelta(seconds=301)
    await indexer.tick()
    assert (await _state(session_factory, project_id)).version > version


async def test_no_usable_key_answers_from_the_word_index(
    app, authed_client: AsyncClient, session_factory, fake_llm
) -> None:
    project_id, nodes = await _book(authed_client)
    required = get_settings().model_copy(
        update={"llm_key_encryption_key": Fernet.generate_key().decode(), "llm_key_policy": "required"}
    )
    app.dependency_overrides[get_settings] = lambda: required
    clock = Clock()
    await _later(_indexer(session_factory, fake_llm, required, clock), clock)
    assert _embedding_inputs(fake_llm) == []
    state = await _state(session_factory, project_id)
    assert state is not None and state.embed_note == "no_key" and state.retry_at is not None
    result = await _search(authed_client, project_id, "nelze skladovat")
    assert result["index"]["state"] == "unavailable"
    assert [r["nodeId"] for r in result["results"]] == [nodes["Kapacita"]]
    assert result["results"][0]["match"] == "exact"
    # Partial word matches stay when nothing could be embedded, and say so.
    partial = await _search(authed_client, project_id, "kapacita fronty")
    assert {r["nodeId"] for r in partial["results"]} == {nodes["Fronty"], nodes["Kapacita"]}
    assert {r["match"] for r in partial["results"]} == {"partial"}
    assert _embedding_inputs(fake_llm) == []


async def test_a_failed_embedding_backs_off(authed_client: AsyncClient, session_factory, fake_llm) -> None:
    project_id, _nodes = await _book(authed_client)
    fake_llm.embeddings_enabled = False
    clock = Clock()
    indexer = _indexer(session_factory, fake_llm, clock=clock)
    await _later(indexer, clock)
    state = await _state(session_factory, project_id)
    assert state.embed_note == "failed" and state.failures == 1 and state.embedded_model is None
    assert _aware(state.retry_at) == clock.now + timedelta(seconds=book_search.BACKOFF_BASE_S)
    calls = len(fake_llm.calls)
    await indexer.tick()  # before retry_at: nothing
    assert len(fake_llm.calls) == calls
    # The search still answers, from the words.
    result = await _search(authed_client, project_id, "nelze skladovat")
    assert result["results"] and result["index"]["state"] == "building"
    fake_llm.embeddings_enabled = True
    clock.advance(book_search.BACKOFF_BASE_S)
    await indexer.tick()
    state = await _state(session_factory, project_id)
    assert state.embed_note is None and state.failures == 0 and state.embedded_model is not None


async def test_a_failed_query_embedding_says_unavailable(
    authed_client: AsyncClient, session_factory, fake_llm
) -> None:
    project_id, nodes = await _book(authed_client)
    clock = Clock()
    await _later(_indexer(session_factory, fake_llm, clock=clock), clock)
    fake_llm.embeddings_enabled = False
    result = await _search(authed_client, project_id, "nelze skladovat")
    assert result["index"]["state"] == "unavailable"
    assert [r["nodeId"] for r in result["results"]] == [nodes["Kapacita"]]


async def test_a_run_on_the_same_key_slows_embedding_down(
    authed_client: AsyncClient, session_factory, fake_llm, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(book_search, "EMBED_BATCH", 1)
    project_id, _nodes = await _book(authed_client)
    real = book_search.SqlAlchemyBookIndexRepository.running_runs_on_key
    seen: list[uuid.UUID | None] = []

    async def busy(self, owner_id):  # noqa: ANN001, ANN202
        seen.append(owner_id)
        assert await real(self, owner_id) == 0  # the query itself runs
        return 1

    monkeypatch.setattr(book_search.SqlAlchemyBookIndexRepository, "running_runs_on_key", busy)
    clock = Clock()
    indexer = _indexer(session_factory, fake_llm, clock=clock)
    await _later(indexer, clock)
    assert len(_embedding_inputs(fake_llm)) == 1  # one batch, then a pause
    assert seen == [None]  # the owner has no key of their own: the deployment key's runs count
    state = await _state(session_factory, project_id)
    assert _aware(state.retry_at) == clock.now + timedelta(seconds=get_settings().book_index_busy_pause_s)
    clock.advance(get_settings().book_index_busy_pause_s)
    await indexer.tick()
    assert len(_embedding_inputs(fake_llm)) == 2


async def test_search_needs_a_live_project(authed_client: AsyncClient) -> None:
    missing = await authed_client.post(f"/api/v1/projects/{uuid.uuid4()}/search", json={"query": "anything"})
    assert missing.status_code == 404
    project_id, _nodes = await _book(authed_client)
    too_long = await authed_client.post(f"/api/v1/projects/{project_id}/search", json={"query": "x" * 501})
    assert too_long.status_code == 422


async def test_search_requires_login(client: AsyncClient) -> None:
    response = await client.post(
        f"/api/v1/projects/{uuid.uuid4()}/search",
        json={"query": "anything"},
        headers={"X-Requested-With": "XMLHttpRequest"},
    )
    assert response.status_code == 401


def test_offsets_and_relocation() -> None:
    text = "a🙂b ččč"
    assert utf16_offset(text, 2) == 3 and utf16_offset(text, len(text)) == 8
    assert locate("xx PASSAGE yy", 3, 10, "PASSAGE") == (3, 10)
    assert locate("PASSAGE xx PASSAGE", 9, 16, "PASSAGE") == (11, 18)  # the nearest occurrence
    assert locate("a PASSAGE", 0, 7, "PASSAGE") == (2, 9)
    assert locate("gone", 0, 7, "PASSAGE") is None


async def test_a_section_without_passages_counts_as_indexed(
    authed_client: AsyncClient, session_factory, fake_llm
) -> None:
    project_id, nodes = await _book(authed_client)
    await _write(authed_client, project_id, nodes["Kapitola"], "## Úvod\n")
    clock = Clock()
    indexer = _indexer(session_factory, fake_llm, clock=clock)
    await _later(indexer, clock)
    version = (await _state(session_factory, project_id)).version
    result = await _search(authed_client, project_id, "nelze skladovat")
    assert result["index"] == {"state": "ready", "sections": 3, "indexed": 3}
    # Not split again on every pass.
    async with session_factory() as session:
        await session.execute(update(BookIndexStateRecord).values(checked_at=clock.now - timedelta(days=1)))
        await session.commit()
    await _later(indexer, clock)
    assert (await _state(session_factory, project_id)).version == version


async def test_a_failing_project_does_not_stop_the_others(
    authed_client: AsyncClient, session_factory, fake_llm, monkeypatch: pytest.MonkeyPatch
) -> None:
    first, _ = await _book(authed_client)
    second, _ = await _book(authed_client)
    real = BookIndexer.index_words

    async def poisoned(self, project_id, changed):  # noqa: ANN001, ANN202
        if str(project_id) == first:
            raise RuntimeError("poison")
        return await real(self, project_id, changed)

    monkeypatch.setattr(BookIndexer, "index_words", poisoned)
    clock = Clock()
    indexer = _indexer(session_factory, fake_llm, clock=clock)
    await _later(indexer, clock)
    assert await _state(session_factory, first) is None
    state = await _state(session_factory, second)
    assert state is not None and state.embedded_model is not None
    # Set aside, not retried at once.
    calls: list[str] = []
    monkeypatch.setattr(BookIndexer, "index_words", lambda self, project_id, changed: calls.append(str(project_id)) or real(self, project_id, changed))
    await indexer.tick()
    assert first not in calls


async def test_the_index_embeds_with_the_owners_key_and_the_query_with_the_searchers(
    app, authed_client: AsyncClient, authed_client_2: AsyncClient, session_factory, fake_llm,
    monkeypatch: pytest.MonkeyPatch, seeded_user_2,
) -> None:
    enabled = get_settings().model_copy(update={"llm_key_encryption_key": Fernet.generate_key().decode()})
    app.dependency_overrides[get_settings] = lambda: enabled
    keys: list[tuple[str, str]] = []
    handle = fake_llm.handle

    def recording(method, url, headers, body):  # noqa: ANN001, ANN202
        lowered = {k.lower(): v for k, v in headers.items()}
        if str(url).endswith("/embeddings"):
            keys.append((json.loads(body)["input"][0][:20], lowered.get("authorization", "")))
        return handle(method, url, headers, body)

    monkeypatch.setattr(fake_llm, "handle", recording)
    for client, key in ((authed_client, "sk-owner-key-0001"), (authed_client_2, "sk-searcher-key-0002")):
        stored = await client.put("/api/v1/auth/me/llm-key", json={"apiKey": key})
        assert stored.status_code == 200, stored.text
    project_id, _nodes = await _book(authed_client)
    await share(session_factory, project_id, seeded_user_2, "editor")  # issue #341: a member
    clock = Clock()
    await _later(_indexer(session_factory, fake_llm, enabled, clock), clock)
    assert keys and all(auth == "Bearer sk-owner-key-0001" for _text, auth in keys)
    keys.clear()
    await _search(authed_client_2, project_id, "nelze skladovat")
    assert [auth for _text, auth in keys] == ["Bearer sk-searcher-key-0002"]


async def test_a_dedicated_embedding_key_wins(authed_client: AsyncClient, session_factory, fake_llm, monkeypatch) -> None:
    seen: list[str] = []
    handle = fake_llm.handle

    def recording(method, url, headers, body):  # noqa: ANN001, ANN202
        if str(url).endswith("/embeddings"):
            seen.append({k.lower(): v for k, v in headers.items()}.get("authorization", ""))
        return handle(method, url, headers, body)

    monkeypatch.setattr(fake_llm, "handle", recording)
    await _book(authed_client)
    clock = Clock()
    indexer = BookIndexer(
        session_factory.kw["bind"], session_factory, get_settings(),
        env={**ENV, "AUTOGENBOOK_EMBED_API_KEY": "sk-embed-only"}, clock=clock, transport=fake_llm.transport(),
    )
    await _later(indexer, clock)
    assert seen and set(seen) == {"Bearer sk-embed-only"}


@pytest.mark.skipif("sqlite" in os.environ.get("TEST_DATABASE_URL", "sqlite"), reason="Postgres advisory locks")
async def test_one_replica_at_a_time(authed_client: AsyncClient, session_factory, fake_llm) -> None:
    project_id, _nodes = await _book(authed_client)
    engine = session_factory.kw["bind"]
    async with engine.connect() as other:
        assert await other.scalar(text("SELECT pg_try_advisory_lock(:key)"), {"key": book_search._INDEX_ADVISORY_LOCK_KEY})
        clock = Clock()
        await _later(_indexer(session_factory, fake_llm, clock=clock), clock)
        assert await _state(session_factory, project_id) is None  # the other replica holds the loop
        await other.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": book_search._INDEX_ADVISORY_LOCK_KEY})
        await other.commit()
    await _later(_indexer(session_factory, fake_llm, clock=clock), clock)
    assert await _state(session_factory, project_id) is not None


async def test_an_embedding_step_that_raises_backs_off_doubling(
    authed_client: AsyncClient, session_factory, fake_llm, monkeypatch: pytest.MonkeyPatch
) -> None:
    project_id, _nodes = await _book(authed_client)

    async def broken(self, *args, **kwargs):  # noqa: ANN001, ANN002, ANN003, ANN202
        raise RuntimeError("after the request")

    monkeypatch.setattr(BookIndexer, "embed", broken)
    clock = Clock()
    indexer = _indexer(session_factory, fake_llm, clock=clock)
    await _later(indexer, clock)
    delays = []
    for _ in range(3):
        state = await _state(session_factory, project_id)
        delays.append((_aware(state.retry_at) - clock.now).total_seconds())
        clock.now = _aware(state.retry_at)
        await indexer.tick()
    assert delays == [30.0, 60.0, 120.0]
    assert (await _state(session_factory, project_id)).failures == 4


async def test_a_book_with_nothing_to_embed_needs_no_key(authed_client: AsyncClient, session_factory, fake_llm) -> None:
    required = get_settings().model_copy(
        update={"llm_key_encryption_key": Fernet.generate_key().decode(), "llm_key_policy": "required"}
    )
    project = await authed_client.post("/api/v1/projects", json={"title": "Prázdná", "topic": "x", "language": "cs"})
    project_id = project.json()["id"]
    outline = await authed_client.put(f"/api/v1/projects/{project_id}/outline", json=[{"title": "Úvod"}])
    assert outline.status_code == 200
    clock = Clock()
    await _later(_indexer(session_factory, fake_llm, required, clock), clock)
    state = await _state(session_factory, project_id)
    assert state.embed_note is None and state.embedded_model is not None


async def test_nothing_found_lists_the_closest_passages_as_weak(
    authed_client: AsyncClient, session_factory, fake_llm, monkeypatch: pytest.MonkeyPatch
) -> None:
    # No similarity is high enough, no passage holds every word: the closest passages, weak.
    monkeypatch.setattr(book_search, "BookSearch", functools.partial(BookSearch, min_similarity=2.0))
    project_id, nodes = await _book(authed_client)
    clock = Clock()
    await _later(_indexer(session_factory, fake_llm, clock=clock), clock)
    found = await _search(authed_client, project_id, "dlouhé čekání na planetě Mars")
    assert found["index"]["state"] == "ready"
    assert 1 <= len(found["results"]) <= 3 and {r["match"] for r in found["results"]} == {"weak"}
    assert found["results"][0]["nodeId"] == nodes["Fronty"]
    # A whole word match is a real hit: no weak ones next to it.
    exact = await _search(authed_client, project_id, "dlouhé čekání")
    assert exact["results"] and "weak" not in {r["match"] for r in exact["results"]}


async def test_no_weak_matches_while_the_query_cannot_be_embedded(
    authed_client: AsyncClient, session_factory, fake_llm, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(book_search, "BookSearch", functools.partial(BookSearch, min_similarity=2.0))
    project_id, _nodes = await _book(authed_client)
    clock = Clock()
    await _later(_indexer(session_factory, fake_llm, clock=clock), clock)
    fake_llm.embeddings_enabled = False
    found = await _search(authed_client, project_id, "dlouhé čekání na planetě Mars")
    assert found["index"]["state"] == "unavailable"
    assert found["results"] and {r["match"] for r in found["results"]} == {"partial"}


async def test_a_new_tokeniser_rebuilds_the_words_and_keeps_the_vectors(
    authed_client: AsyncClient, session_factory, fake_llm, monkeypatch: pytest.MonkeyPatch
) -> None:
    import engine.retrieval.book as engine_book

    project_id, _nodes = await _book(authed_client)
    clock = Clock()
    await _later(_indexer(session_factory, fake_llm, clock=clock), clock)
    before = await _state(session_factory, project_id)
    embedded = len(_embedding_inputs(fake_llm))
    async with session_factory() as session:
        vectors = set((await session.execute(select(BookPassageVectorRecord.digest))).scalars())

    # A deploy with a new tokeniser: nothing in the book changed, the index is behind.
    monkeypatch.setattr(engine_book, "TOKENS_VERSION", engine_book.TOKENS_VERSION + 1)
    behind = await _search(authed_client, project_id, "dlouhé čekání")
    assert behind["index"]["state"] == "building" and behind["index"]["indexed"] == 0
    await _indexer(session_factory, fake_llm, clock=clock).tick()  # a new worker's first pass
    after = await _state(session_factory, project_id)
    assert after.version > before.version and after.embedded_model == before.embedded_model
    assert len(_embedding_inputs(fake_llm)) == embedded + 1  # only the query above: no passage embedded again
    async with session_factory() as session:
        assert set((await session.execute(select(BookPassageVectorRecord.digest))).scalars()) == vectors
    ready = await _search(authed_client, project_id, "dlouhé čekání")
    assert ready["index"] == {"state": "ready", "sections": 2, "indexed": 2}
