"""Search in the book (issue #292): the index of a project's passages and the
search over it.

The index is derived data, built from the outline by the worker's book-index
loop (`BookIndexer`), never by the write paths: whatever changes a section -
an autosave, a run, a revision, an import, a delete - moves
`outline_nodes.updated_at`, and a project whose newest outline row is newer
than the index is due. Due projects are taken once they have been quiet for
`BOOK_INDEX_QUIET_S` (typing does not queue work per keystroke), or once the
index is `BOOK_INDEX_MAX_DELAY_S` behind, and checked once more
`BOOK_INDEX_RECHECK_S` after their last change (a transaction that committed
after the check with an older timestamp). One replica at a time runs the loop
(a Postgres advisory lock), so at most one embedding request is in flight per
deployment.

Each project goes through two steps:
1. Words: the sections whose text, titles or language changed
   (`engine.retrieval.book.section_digest`) are split into passages again,
   with their word tokens. No gateway call.
2. Embeddings: the passages whose indexed text (`Passage.digest`) has no
   vector yet are embedded in batches of `EMBED_BATCH`, with the owner's own
   key, else the deployment key (`LLM_KEY_POLICY`); a dedicated
   `AUTOGENBOOK_EMBED_API_KEY` wins, as in runs. While a run on the same key
   is running, one batch per `BOOK_INDEX_BUSY_PAUSE_S` (the run uses three of
   the gateway's four parallel requests per key). Failures back off.

The search (`BookSearchService`) answers from whatever is indexed: hybrid
(word index + embeddings, `engine.retrieval.book.BookSearch`) when the query
can be embedded with the searching user's key, else from the word index
alone. Each hit is checked against the section's current text and its
offsets returned in UTF-16 code units (JavaScript string indices).
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import time
import uuid
from collections import OrderedDict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Literal

import httpx
import numpy as np
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from api.core.errors import NotFound
from api.core.secrets import LlmKeyCipher, LlmKeyDecryptError
from api.core.settings import Settings
from api.domain.models import OutlineNode, Project, User
from api.domain.outline import assign_positions
from api.infrastructure.db.book_index_repository import (
    IndexCandidate,
    SqlAlchemyBookIndexRepository,
    StoredPassage,
)
from api.infrastructure.db.outline_repository import SqlAlchemyOutlineRepository
from api.infrastructure.db.repositories import SqlAlchemyProjectRepository
from api.infrastructure.db.user_repository import SqlAlchemyUserRepository
from engine.config import EmbeddingEndpoint, LLMSettings, embedding_endpoint, is_openrouter, llm_settings_from_env
from engine.errors import ConfigError, ReviseConfigError
from engine.events import MemorySink
from engine.llm.client import LLMClient
from engine.llm.usage import UsageLedger
from engine.retrieval.book import (
    BOOK_SEARCH_INSTRUCTION,
    BookSearch,
    Passage,
    passage_tokens,
    section_digest,
    snippet,
    split_passages,
    vector_bytes,
    vectors_from_bytes,
)
from engine.retrieval.dense import EmbeddingBackend, RemoteEmbeddings
from engine.spec.language import detect_language, normalize_language

if TYPE_CHECKING:  # pragma: no cover
    from api.application.revisions import RevisionRunner

logger = logging.getLogger(__name__)

EMBED_BATCH = 32
# A query shorter than this gets no results (the app's own exact search covers it).
QUERY_MIN_CHARS = 3
NO_KEY_RETRY_S = 600.0  # a key may be stored later
BACKOFF_BASE_S = 30.0
BACKOFF_MAX_S = 3600.0
# One project does not hold the loop longer than this per tick; the rest of its
# backlog continues next tick, after the other due projects.
EMBED_BUDGET_S = 60.0
# `pg_try_advisory_lock` key of the book-index loop: one replica at a time. Outside
# `hashtext()`'s int4 range, like the housekeeping sweep's key (api/worker/__main__.py).
_INDEX_ADVISORY_LOCK_KEY = 2**40 + 292

IndexState = Literal["ready", "building", "unavailable"]
Match = Literal["exact", "meaning", "both"]


# ------------------------------------------------------------- shared pieces
def section_titles(nodes: Sequence[OutlineNode]) -> dict[uuid.UUID, list[str]]:
    """Each node's heading path: its ancestors' titles and its own."""
    by_id = {node.id: node for node in nodes}
    out: dict[uuid.UUID, list[str]] = {}

    def path(node: OutlineNode, seen: frozenset[uuid.UUID] = frozenset()) -> list[str]:
        if node.id in out:
            return out[node.id]
        parent = by_id.get(node.parent_id) if node.parent_id is not None else None
        titles = (path(parent, seen | {node.id}) if parent is not None and parent.id not in seen else []) + [node.title]
        out[node.id] = titles
        return titles

    for node in nodes:
        path(node)
    return out


def book_language(project: Project, nodes: Sequence[OutlineNode]) -> str:
    """The project's language, else the one its text is written in."""
    return normalize_language(project.language or "") or detect_language(
        "\n\n".join(node.content_markdown for node in nodes if node.content_markdown.strip())[:20000]
    )


def current_digests(nodes: Sequence[OutlineNode], lang: str) -> dict[uuid.UUID, str]:
    """`section_digest` of every node with text."""
    titles = section_titles(nodes)
    return {
        node.id: section_digest(node.content_markdown, titles[node.id], lang)
        for node in nodes
        if node.content_markdown.strip()
    }


def utf16_offset(text: str, index: int) -> int:
    """A code-point offset into `text` as a UTF-16 code-unit offset."""
    return len(text[:index].encode("utf-16-le")) // 2


def locate(content: str, start: int, end: int, raw: str) -> tuple[int, int] | None:
    """Where the passage `raw` cut from `[start, end)` is in `content` now: in
    place, else its occurrence nearest to `start`, else None (edited since)."""
    if content[start:end] == raw:
        return start, end
    best: int | None = None
    at = content.find(raw)
    while at != -1:
        if best is None or abs(at - start) < abs(best - start):
            best = at
        at = content.find(raw, at + 1)
    return (best, best + len(raw)) if best is not None else None


@dataclass(frozen=True)
class EmbedKey:
    """`usable`: a key may be used (False: policy `required` and no stored key,
    or a stored key that no longer decrypts). `api_key` None: the deployment key."""

    usable: bool
    api_key: str | None = None


async def stored_key(settings: Settings, session: AsyncSession, user_id: uuid.UUID | None) -> EmbedKey:
    """The key work for `user_id` runs on, as runs and revisions choose it."""
    cipher = LlmKeyCipher.from_settings(settings)
    if cipher is None:
        return EmbedKey(True)
    user = await SqlAlchemyUserRepository(session).get_by_id(user_id) if user_id is not None else None
    encrypted = user.llm_api_key_encrypted if user is not None and user.is_active else None
    if encrypted:
        try:
            return EmbedKey(True, cipher.decrypt(encrypted))
        except LlmKeyDecryptError:
            return EmbedKey(False)
    return EmbedKey(settings.llm_key_policy != "required")


def embed_target(env: Mapping[str, str], llm: LLMSettings) -> EmbeddingEndpoint | None:
    """The embedding endpoint for chat settings `llm`, or None when no key
    would be sent (OpenRouter without a key)."""
    endpoint = embedding_endpoint(env, llm)
    if not endpoint.api_key and is_openrouter(endpoint.base_url):
        return None
    return endpoint


def embedder(client: LLMClient, endpoint: EmbeddingEndpoint) -> RemoteEmbeddings:
    return RemoteEmbeddings(
        client, model=endpoint.model, base_url=endpoint.base_url, api_key=endpoint.api_key,
        limited=not endpoint.dedicated, instruction=BOOK_SEARCH_INSTRUCTION,
    )


def _aware(value: datetime | None) -> datetime | None:
    if value is None or value.tzinfo is not None:
        return value
    return value.replace(tzinfo=timezone.utc)


# ------------------------------------------------------------------ indexer
class BookIndexer:
    """The worker's book-index loop (see the module docstring). `tick()` does
    one pass; `run()` repeats it every `BOOK_INDEX_POLL_S` until `stop`."""

    def __init__(
        self,
        engine: AsyncEngine,
        session_factory: async_sessionmaker[AsyncSession],
        settings: Settings,
        *,
        env: Mapping[str, str] | None = None,
        clock: Callable[[], datetime] | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        import os

        self._engine = engine
        self._session_factory = session_factory
        self._settings = settings
        self._env = os.environ if env is None else env
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._transport = transport

    async def run(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            try:
                await self.tick(stop)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - a DB/gateway hiccup must not kill the loop
                logger.exception("book index: tick failed")
            try:
                await asyncio.wait_for(stop.wait(), timeout=self._settings.book_index_poll_s)
            except asyncio.TimeoutError:
                pass

    async def tick(self, stop: asyncio.Event | None = None) -> None:
        async with self._engine.connect() as lock_conn:
            postgres = lock_conn.dialect.name == "postgresql"
            if postgres and not await lock_conn.scalar(
                text("SELECT pg_try_advisory_lock(:key)"), {"key": _INDEX_ADVISORY_LOCK_KEY}
            ):
                return
            try:
                await self._tick(stop)
            finally:
                if postgres:
                    try:
                        await lock_conn.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": _INDEX_ADVISORY_LOCK_KEY})
                        await lock_conn.commit()
                    except Exception:  # noqa: BLE001 - a closed connection releases the lock anyway
                        logger.exception("book index: failed to release the advisory lock")

    async def _tick(self, stop: asyncio.Event | None) -> None:
        async with self._session_factory() as session:
            candidates = await SqlAlchemyBookIndexRepository(session).candidates()
        candidates.sort(key=lambda c: c.changed, reverse=True)  # most recently edited first
        for candidate in candidates:
            if stop is not None and stop.is_set():
                return
            if self._words_due(candidate, self._clock()):
                await self.index_words(candidate.project_id, candidate.changed)
        if stop is not None and stop.is_set():
            return
        async with self._session_factory() as session:
            candidates = await SqlAlchemyBookIndexRepository(session).candidates()
        candidates.sort(key=lambda c: c.changed, reverse=True)
        model = embed_model(self._env)
        for candidate in candidates:
            if stop is not None and stop.is_set():
                return
            if self._embed_due(candidate, model, self._clock()):
                await self.embed(candidate.project_id, candidate.owner_id, stop)

    # ------------------------------------------------------------- words
    def _words_due(self, candidate: IndexCandidate, now: datetime) -> bool:
        state = candidate.state
        indexed_through = _aware(state.indexed_through) if state is not None else None
        checked_at = _aware(state.checked_at) if state is not None else None
        if indexed_through is None or checked_at is None:
            return True
        if candidate.changed > indexed_through:
            quiet = now - candidate.changed >= timedelta(seconds=self._settings.book_index_quiet_s)
            late = now - checked_at >= timedelta(seconds=self._settings.book_index_max_delay_s)
            return quiet or late
        recheck = candidate.changed + timedelta(seconds=self._settings.book_index_recheck_s)
        return checked_at < recheck <= now

    async def index_words(self, project_id: uuid.UUID, changed: datetime) -> bool:
        """Step 1 for one project: re-split the sections whose digest changed,
        drop the passages of sections gone or emptied. True when anything changed."""
        async with self._session_factory() as session:
            repo = SqlAlchemyBookIndexRepository(session)
            project = await SqlAlchemyProjectRepository(session).get(project_id)
            if project is None:
                return False
            nodes = await SqlAlchemyOutlineRepository(session).list(project_id)
            lang = book_language(project, nodes)
            titles = section_titles(nodes)
            current = current_digests(nodes, lang)
            stored = await repo.node_digests(project_id)
            drop = [node_id for node_id, digest in stored.items() if current.get(node_id) != digest]
            rows: list[dict[str, object]] = []
            for node in nodes:
                digest = current.get(node.id)
                if digest is None or stored.get(node.id) == digest:
                    continue
                markdown = node.content_markdown
                for position, passage in enumerate(split_passages(str(node.id), markdown, titles[node.id])):
                    rows.append({
                        "node_id": node.id,
                        "position": position,
                        "start": passage.start,
                        "end": passage.end,
                        "kind": passage.kind,
                        "heading": list(passage.heading),
                        "text": passage.text,
                        "raw": markdown[passage.start : passage.end],
                        "tokens": " ".join(passage_tokens(passage, lang)),
                        "digest": passage.digest,
                        "node_digest": digest,
                    })
            touched = bool(drop or rows)
            values: dict[str, object] = {"indexed_through": changed, "checked_at": self._clock()}
            if touched:
                await repo.replace_passages(project_id, drop, rows)
                await repo.prune_vectors(project_id)
                values["embedded_model"] = None
            await repo.save_state(project_id, bump=touched, **values)
            await repo.commit()
        if touched:
            logger.info("book index: project %s: %s section(s) re-split, %s passage(s)", project_id, len(drop) + len({r["node_id"] for r in rows}), len(rows))
        return touched

    # -------------------------------------------------------- embeddings
    def _embed_due(self, candidate: IndexCandidate, model: str, now: datetime) -> bool:
        state = candidate.state
        if state is None or state.embedded_model == model:
            return False
        retry_at = _aware(state.retry_at)
        return retry_at is None or retry_at <= now

    def _embedder(self, key: EmbedKey) -> tuple[EmbeddingBackend, EmbeddingEndpoint, LLMClient] | None:
        try:
            llm = llm_settings_from_env(self._env)
        except ConfigError as exc:
            logger.warning("book index: no LLM settings (%s)", exc)
            return None
        # Background work: a throttled gateway is waited on, but not for the ten minutes a run waits.
        llm = dataclasses.replace(
            llm, api_key=key.api_key or llm.api_key, timeout_s=min(llm.timeout_s, 60.0),
            max_retries=min(llm.max_retries, 2), retry_budget_s=min(llm.retry_budget_s, 120.0),
        )
        endpoint = embed_target(self._env, llm)
        if endpoint is None:
            return None
        client = LLMClient(llm, ledger=UsageLedger(None), sink=MemorySink(), concurrency=1, transport=self._transport)
        return embedder(client, endpoint), endpoint, client

    async def embed(self, project_id: uuid.UUID, owner_id: uuid.UUID | None, stop: asyncio.Event | None = None) -> int:
        """Step 2 for one project: embed what has no vector (within
        `EMBED_BUDGET_S`, one batch while a run on the same key runs).
        Returns the number of passages embedded."""
        async with self._session_factory() as session:
            key = await stored_key(self._settings, session, owner_id)
        made = self._embedder(key) if key.usable else None
        if made is None:
            async with self._session_factory() as session:
                repo = SqlAlchemyBookIndexRepository(session)
                await repo.save_state(project_id, embed_note="no_key", retry_at=self._clock() + timedelta(seconds=NO_KEY_RETRY_S))
                await repo.commit()
            return 0
        backend, endpoint, client = made
        done = 0
        try:
            async with self._session_factory() as session:
                repo = SqlAlchemyBookIndexRepository(session)
                missing = await repo.missing_vectors(project_id, endpoint.model)
                busy = not endpoint.dedicated and await repo.running_runs_on_key(owner_id if key.api_key else None) > 0
                if not missing:
                    await repo.save_state(project_id, embedded_model=endpoint.model, embed_note=None, failures=0, retry_at=None)
                    await repo.commit()
                    return 0
                started = time.monotonic()
                for at in range(0, len(missing), EMBED_BATCH):
                    batch = missing[at : at + EMBED_BATCH]
                    texts = [Passage("", 0, 0, text_, tuple(heading)).index_text for _digest, heading, text_ in batch]
                    try:
                        matrix = np.asarray(await backend.embed(texts, kind="document"), dtype=np.float32)
                    except Exception as exc:  # noqa: BLE001 - the gateway: back off
                        state = await repo.state(project_id)
                        failures = (state.failures if state is not None else 0) + 1
                        delay = min(BACKOFF_MAX_S, BACKOFF_BASE_S * 2 ** (failures - 1))
                        logger.warning("book index: project %s: embedding failed (%s); retry in %.0f s", project_id, type(exc).__name__, delay)
                        await repo.save_state(project_id, embed_note="failed", failures=failures, retry_at=self._clock() + timedelta(seconds=delay))
                        await repo.commit()
                        return done
                    vectors = {digest: vector_bytes(row) for (digest, _h, _t), row in zip(batch, matrix)}
                    await repo.add_vectors(project_id, endpoint.model, int(matrix.shape[1]), vectors)
                    done += len(batch)
                    finished = at + EMBED_BATCH >= len(missing)
                    values: dict[str, object] = {"embed_note": None, "failures": 0, "retry_at": None}
                    if finished:
                        values["embedded_model"] = endpoint.model
                    elif busy:
                        values["retry_at"] = self._clock() + timedelta(seconds=self._settings.book_index_busy_pause_s)
                    await repo.save_state(project_id, bump=True, **values)
                    await repo.commit()
                    if finished or busy or time.monotonic() - started > EMBED_BUDGET_S or (stop is not None and stop.is_set()):
                        break
        finally:
            await client.aclose()
        return done


# ------------------------------------------------------------------- search
@dataclass
class _LoadedIndex:
    version: int
    model: str
    search: BookSearch
    passages: list[StoredPassage]
    node_digests: dict[uuid.UUID, str]
    nodes_with_passages: set[uuid.UUID]
    embedded_nodes: set[uuid.UUID]  # nodes all of whose passages have a vector


class IndexCache:
    """A process's loaded indexes, a few projects, least recently used out."""

    def __init__(self, size: int = 4) -> None:
        self.size = size
        self._items: OrderedDict[uuid.UUID, _LoadedIndex] = OrderedDict()

    def get(self, project_id: uuid.UUID, version: int, model: str) -> _LoadedIndex | None:
        item = self._items.get(project_id)
        if item is None or item.version != version or item.model != model:
            return None
        self._items.move_to_end(project_id)
        return item

    def put(self, project_id: uuid.UUID, item: _LoadedIndex) -> None:
        self._items[project_id] = item
        self._items.move_to_end(project_id)
        while len(self._items) > self.size:
            self._items.popitem(last=False)


_CACHE = IndexCache()


def get_index_cache() -> IndexCache:
    return _CACHE


@dataclass(frozen=True)
class SearchHit:
    node_id: uuid.UUID
    section_number: str
    title: str
    start: int  # UTF-16 code units into the section's current Markdown
    end: int
    snippet: str
    score: float
    match: Match


@dataclass(frozen=True)
class SearchOutcome:
    results: list[SearchHit]
    state: IndexState
    sections: int  # sections with text
    indexed: int  # of those, indexed by words and embeddings as they are now


QueryEmbedder = Callable[[EmbedKey], EmbeddingBackend | None]


class BookSearchService:
    def __init__(
        self,
        session: AsyncSession,
        settings: Settings,
        *,
        query_embedder: QueryEmbedder,
        model: str,
        cache: IndexCache,
    ) -> None:
        self._session = session
        self._settings = settings
        self._query_embedder = query_embedder
        self._model = model
        self._cache = cache
        self._repo = SqlAlchemyBookIndexRepository(session)

    async def _load(self, project_id: uuid.UUID, version: int, lang: str) -> _LoadedIndex:
        cached = self._cache.get(project_id, version, self._model)
        if cached is not None and cached.search.lang == lang:
            return cached
        passages = await self._repo.passages(project_id)
        blobs = await self._repo.vectors(project_id, self._model)
        dims = next((len(blob) // 2 for blob in blobs.values()), 0)
        matrix = vectors_from_bytes([blobs.get(p.digest) for p in passages], dims) if dims else None
        search = BookSearch(
            [Passage(str(p.node_id), p.start, p.end, p.text, tuple(p.heading), p.kind) for p in passages],
            lang=lang,
            vectors=matrix,
            tokens=[p.tokens for p in passages],
        )
        missing = {p.node_id for p in passages if p.digest not in blobs}
        item = _LoadedIndex(
            version=version,
            model=self._model,
            search=search,
            passages=passages,
            node_digests=await self._repo.node_digests(project_id),
            nodes_with_passages={p.node_id for p in passages},
            embedded_nodes={p.node_id for p in passages} - missing,
        )
        self._cache.put(project_id, item)
        return item

    async def search(self, project_id: uuid.UUID, user: User, query: str, *, limit: int = 20) -> SearchOutcome:
        project = await SqlAlchemyProjectRepository(self._session).get(project_id)
        if project is None:
            raise NotFound(f"project {project_id} does not exist")
        nodes = assign_positions(await SqlAlchemyOutlineRepository(self._session).list(project_id))
        lang = book_language(project, nodes)
        current = current_digests(nodes, lang)
        state = await self._repo.state(project_id)
        index = await self._load(project_id, state.version if state is not None else -1, lang)
        words_current = {node_id for node_id, digest in current.items() if index.node_digests.get(node_id) == digest}
        # A section with text but no passage (only headings) is indexed when its words are.
        indexed = {
            node_id for node_id in words_current
            if node_id in index.embedded_nodes or node_id not in index.nodes_with_passages
        }
        user_key = await stored_key(self._settings, self._session, user.id)
        backend = self._query_embedder(user_key) if user_key.usable else None
        # No meaning hits at all: the query cannot be embedded, or the passages never can be.
        cannot_embed = state is not None and state.embed_note == "no_key" and not index.search.embedded.any()
        unavailable = backend is None or cannot_embed
        query = query.strip()
        hits: list[SearchHit] = []
        dense_failed = False
        if len(query) >= QUERY_MIN_CHARS and index.passages:
            result = await index.search.search(query, limit=limit, rerank=False, embedder=backend)
            dense_failed = backend is not None and index.search.embedded.any() and not result.dense_used
            by_id = {node.id: node for node in nodes}
            for hit in result.hits:
                stored = index.passages[hit.passage]
                node = by_id.get(stored.node_id)
                if node is None:
                    continue
                content = node.content_markdown
                place = locate(content, stored.start, stored.end, stored.raw)
                if place is None:
                    continue
                start, end = place
                match: Match = "both" if hit.exact and hit.meaning else ("meaning" if hit.meaning else "exact")
                hits.append(SearchHit(
                    node_id=node.id,
                    section_number=node.section_number or "",
                    title=node.title,
                    start=utf16_offset(content, start),
                    end=utf16_offset(content, end),
                    snippet=snippet(index.search.passages[hit.passage], query, lang),
                    score=round(float(hit.score), 6),
                    match=match,
                ))
        if unavailable or dense_failed:
            index_state: IndexState = "unavailable"
        elif len(indexed) < len(current):
            index_state = "building"
        else:
            index_state = "ready"
        return SearchOutcome(results=hits, state=index_state, sections=len(current), indexed=len(indexed))


def runner_query_embedder(runner: "RevisionRunner") -> QueryEmbedder:
    """Query embeddings from the API process, on the revision runner's shared
    clients (one per endpoint and key): the user's key, else the deployment
    key, a dedicated embedding key winning. A query is one short request."""

    def make(key: EmbedKey) -> EmbeddingBackend | None:
        try:
            llm = runner.llm_settings(model=None, api_key=key.api_key)
        except (ConfigError, ReviseConfigError) as exc:
            logger.warning("book search: no LLM settings (%s)", exc)
            return None
        llm = dataclasses.replace(llm, timeout_s=min(llm.timeout_s, 15.0), max_retries=0, retry_budget_s=min(llm.retry_budget_s, 5.0))
        endpoint = embed_target(runner.environment, llm)
        if endpoint is None:
            return None
        return embedder(runner.pool.client_for(llm), endpoint)

    return make


def embed_model(env: Mapping[str, str]) -> str:
    """The embedding model of this deployment (vectors are stored per model)."""
    return embedding_endpoint(env, LLMSettings()).model
