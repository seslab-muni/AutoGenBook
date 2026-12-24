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
   (`engine.retrieval.book.section_digest`, which covers the splitter's and
   the tokeniser's versions too) are split into passages again, with their
   word tokens. No gateway call. A worker's first pass checks every project,
   so a deploy that changes the splitter or the tokeniser rebuilds quiet
   books as well; a passage whose indexed text is unchanged keeps its vector.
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
import contextlib
import dataclasses
import logging
import time
import uuid
from collections import OrderedDict
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager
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
from api.infrastructure.db.models import BookIndexStateRecord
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
from engine.revision import interactive_client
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
# Embedding work per pass of the loop; the rest continues next pass, after the words step of
# every project again (fresh edits never wait behind a long backlog).
EMBED_TICK_BUDGET_S = 30.0
# `pg_try_advisory_lock` key of the book-index loop: one replica at a time. Outside
# `hashtext()`'s int4 range, like the housekeeping sweep's key (api/worker/__main__.py).
_INDEX_ADVISORY_LOCK_KEY = 2**40 + 292

IndexState = Literal["ready", "building", "unavailable"]
Match = Literal["exact", "partial", "meaning", "both", "weak"]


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
    one pass; `run()` repeats it every `BOOK_INDEX_POLL_S` until `stop`.

    A pass runs the words step of every due project, then embeds due projects
    for at most `EMBED_TICK_BUDGET_S`, so fresh edits never wait behind a long
    embedding backlog (the next pass starts with words again). A project whose
    step raises is set aside (doubling, at most an hour) without stopping the
    others."""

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
        self._set_aside: dict[uuid.UUID, tuple[int, datetime]] = {}  # project -> (failures, until)
        # Projects whose words this process has checked: the first pass checks every project, so a
        # deploy that changes the splitter or the tokeniser re-splits quiet books too.
        self._checked: set[uuid.UUID] = set()

    async def run(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            try:
                await self.tick(stop)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - a DB hiccup must not kill the loop
                logger.exception("book index: tick failed")
            try:
                await asyncio.wait_for(stop.wait(), timeout=self._settings.book_index_poll_s)
            except asyncio.TimeoutError:
                pass

    async def tick(self, stop: asyncio.Event | None = None) -> None:
        async with self._engine.connect() as lock_conn:
            postgres = lock_conn.dialect.name == "postgresql"
            if postgres:
                acquired = await lock_conn.scalar(
                    text("SELECT pg_try_advisory_lock(:key)"), {"key": _INDEX_ADVISORY_LOCK_KEY}
                )
                # A session-level lock outlives the transaction: the connection does not sit
                # idle in a transaction for the whole pass.
                await lock_conn.commit()
                if not acquired:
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

    async def _candidates(self) -> list[IndexCandidate]:
        async with self._session_factory() as session:
            candidates = await SqlAlchemyBookIndexRepository(session).candidates()
        candidates.sort(key=lambda c: c.changed, reverse=True)  # most recently edited first
        return [c for c in candidates if not self._is_set_aside(c.project_id)]

    def _is_set_aside(self, project_id: uuid.UUID) -> bool:
        entry = self._set_aside.get(project_id)
        return entry is not None and entry[1] > self._clock()

    def _set_project_aside(self, project_id: uuid.UUID) -> None:
        """A words step that raised: it costs no gateway request, so its backoff
        is this process's (the embedding step's is stored, `_embed_failed`)."""
        failures = self._set_aside.get(project_id, (0, self._clock()))[0] + 1
        delay = min(BACKOFF_MAX_S, BACKOFF_BASE_S * 2 ** (failures - 1))
        logger.exception("book index: project %s: words step failed; set aside for %.0f s", project_id, delay)
        self._set_aside[project_id] = (failures, self._clock() + timedelta(seconds=delay))

    async def _embed_failed(self, project_id: uuid.UUID) -> None:
        """Back the project's embedding off in its state row (shared by every
        replica, kept across restarts): 30 s, doubling, at most an hour."""
        async with self._session_factory() as session:
            repo = SqlAlchemyBookIndexRepository(session)
            state = await repo.state(project_id)
            failures = (state.failures if state is not None else 0) + 1
            delay = min(BACKOFF_MAX_S, BACKOFF_BASE_S * 2 ** (failures - 1))
            await repo.save_state(project_id, embed_note="failed", failures=failures, retry_at=self._clock() + timedelta(seconds=delay))
            await repo.commit()
        logger.warning("book index: project %s: embedding retried in %.0f s", project_id, delay)

    async def _tick(self, stop: asyncio.Event | None) -> None:
        def stopped() -> bool:
            return stop is not None and stop.is_set()

        for candidate in await self._candidates():
            if stopped():
                return
            try:
                await self._words(candidate)
                self._set_aside.pop(candidate.project_id, None)
            except Exception:  # noqa: BLE001 - one project must not stop the others
                self._set_project_aside(candidate.project_id)
        model = embed_model(self._env)
        started = time.monotonic()
        busy_keys: set[object] = set()  # keys a running run uses that had their one batch this pass
        for candidate in await self._candidates():
            left = EMBED_TICK_BUDGET_S - (time.monotonic() - started)
            if stopped() or left <= 0:
                return
            if not self._embed_due(candidate, model, self._clock()):
                continue
            try:
                await self.embed(candidate.project_id, candidate.owner_id, stop, budget_s=left, busy_keys=busy_keys)
            except Exception:  # noqa: BLE001 - one project must not stop the others
                logger.exception("book index: project %s: embedding step failed", candidate.project_id)
                await self._embed_failed(candidate.project_id)

    # ------------------------------------------------------------- words
    async def _words(self, candidate: IndexCandidate) -> None:
        now = self._clock()
        state = candidate.state
        if state is not None and state.indexed_through is not None and state.dirty_since is None:
            if candidate.changed > _aware(state.indexed_through):  # type: ignore[operator]
                # The first time the loop sees the index behind: `BOOK_INDEX_MAX_DELAY_S` counts from here.
                async with self._session_factory() as session:
                    repo = SqlAlchemyBookIndexRepository(session)
                    await repo.save_state(candidate.project_id, dirty_since=now)
                    await repo.commit()
        if self._words_due(candidate, now):
            await self.index_words(candidate.project_id, candidate.changed)
        self._checked.add(candidate.project_id)

    def _words_due(self, candidate: IndexCandidate, now: datetime) -> bool:
        state = candidate.state
        indexed_through = _aware(state.indexed_through) if state is not None else None
        checked_at = _aware(state.checked_at) if state is not None else None
        if indexed_through is None or checked_at is None or candidate.project_id not in self._checked:
            return True
        if candidate.changed > indexed_through:
            behind_since = _aware(state.dirty_since) or now  # type: ignore[union-attr]
            quiet = now - candidate.changed >= timedelta(seconds=self._settings.book_index_quiet_s)
            late = now - behind_since >= timedelta(seconds=self._settings.book_index_max_delay_s)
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
            state = await repo.state(project_id)
            stored_bare = {uuid.UUID(k): v for k, v in ((state.bare_sections if state is not None else None) or {}).items()}
            stored = {**stored_bare, **await repo.node_digests(project_id)}
            drop = [node_id for node_id, digest in stored.items() if current.get(node_id) != digest]
            rows: list[dict[str, object]] = []
            # Sections with text but no passage (only headings, a rule, an image without a caption).
            bare = {node_id: digest for node_id, digest in stored_bare.items() if current.get(node_id) == digest}
            for node in nodes:
                digest = current.get(node.id)
                if digest is None or stored.get(node.id) == digest:
                    continue
                markdown = node.content_markdown
                passages = split_passages(str(node.id), markdown, titles[node.id])
                if not passages:
                    bare[node.id] = digest
                for position, passage in enumerate(passages):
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
            touched = bool(drop or rows) or bare != stored_bare
            values: dict[str, object] = {
                "indexed_through": changed, "checked_at": self._clock(), "dirty_since": None,
                "bare_sections": {str(k): v for k, v in bare.items()},
            }
            if drop or rows:
                await repo.replace_passages(project_id, drop, rows)
                await repo.prune_vectors(project_id)
                values["embedded_model"] = None
            await repo.save_state(project_id, bump=touched, **values)
            await repo.commit()
        if touched:
            logger.info("book index: project %s: %s section(s) re-split, %s passage(s)", project_id, len(set(drop) | {r["node_id"] for r in rows}), len(rows))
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

    async def embed(
        self,
        project_id: uuid.UUID,
        owner_id: uuid.UUID | None,
        stop: asyncio.Event | None = None,
        *,
        budget_s: float = EMBED_TICK_BUDGET_S,
        busy_keys: set[object] | None = None,
    ) -> int:
        """Step 2 for one project: embed what has no vector, for at most
        `budget_s`. While a run on the same key runs, one batch per key and
        pass (`busy_keys`), then a pause. Returns the passages embedded."""
        busy_keys = set() if busy_keys is None else busy_keys
        model = embed_model(self._env)
        async with self._session_factory() as session:
            repo = SqlAlchemyBookIndexRepository(session)
            if not await repo.missing_vectors(project_id, model):  # nothing to embed: no key needed
                await repo.save_state(project_id, embedded_model=model, embed_note=None, failures=0, retry_at=None)
                await repo.commit()
                return 0
            key = await stored_key(self._settings, session, owner_id)
        made = self._embedder(key) if key.usable else None
        if made is None:
            async with self._session_factory() as session:
                repo = SqlAlchemyBookIndexRepository(session)
                await repo.save_state(project_id, embed_note="no_key", retry_at=self._clock() + timedelta(seconds=NO_KEY_RETRY_S))
                await repo.commit()
            return 0
        backend, endpoint, client = made
        key_id: object = ("owner", owner_id) if key.api_key else ("deployment",)
        done = 0
        try:
            async with self._session_factory() as session:
                repo = SqlAlchemyBookIndexRepository(session)
                missing = await repo.missing_vectors(project_id, endpoint.model)
                if not missing:
                    await repo.save_state(project_id, embedded_model=endpoint.model, embed_note=None, failures=0, retry_at=None)
                    await repo.commit()
                    return 0
                busy = not endpoint.dedicated and await repo.running_runs_on_key(owner_id if key.api_key else None) > 0
                if busy and key_id in busy_keys:
                    return 0  # this key's one batch of the pass went to another project
                started = time.monotonic()
                for at in range(0, len(missing), EMBED_BATCH):
                    batch = missing[at : at + EMBED_BATCH]
                    texts = [Passage("", 0, 0, text_, tuple(heading)).index_text for _digest, heading, text_ in batch]
                    try:
                        matrix = np.asarray(await backend.embed(texts, kind="document"), dtype=np.float32)
                        if matrix.ndim != 2 or matrix.shape[0] != len(batch) or not matrix.shape[1]:
                            raise ValueError(f"{matrix.shape} vectors for {len(batch)} passages")
                        vectors = {digest: vector_bytes(row) for (digest, _h, _t), row in zip(batch, matrix)}
                        await repo.add_vectors(project_id, endpoint.model, int(matrix.shape[1]), vectors)
                    except Exception as exc:  # noqa: BLE001 - the gateway or a bad answer: back off
                        await session.rollback()
                        logger.warning("book index: project %s: embedding failed (%s)", project_id, type(exc).__name__)
                        await self._embed_failed(project_id)
                        return done
                    done += len(batch)
                    finished = at + EMBED_BATCH >= len(missing)
                    values: dict[str, object] = {"embed_note": None, "failures": 0, "retry_at": None}
                    if busy:
                        busy_keys.add(key_id)
                    if finished:
                        values["embedded_model"] = endpoint.model
                    elif busy:
                        values["retry_at"] = self._clock() + timedelta(seconds=self._settings.book_index_busy_pause_s)
                    await repo.save_state(project_id, bump=True, **values)
                    await repo.commit()
                    if finished or busy or time.monotonic() - started > budget_s or (stop is not None and stop.is_set()):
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
    node_digests: dict[uuid.UUID, str]  # the section digest each indexed section was built from
    embedded_nodes: set[uuid.UUID]  # sections all of whose passages have a vector
    bare_nodes: set[uuid.UUID]  # sections with text but no passage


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


# The embedding backend of one query, opened for it and closed after; None when no key is usable.
QueryEmbedder = Callable[[EmbedKey], AbstractAsyncContextManager[EmbeddingBackend] | None]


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

    async def _load(self, project_id: uuid.UUID, state: BookIndexStateRecord | None, lang: str) -> _LoadedIndex:
        version = state.version if state is not None else -1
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
        bare = {uuid.UUID(k): v for k, v in ((state.bare_sections if state is not None else None) or {}).items()}
        item = _LoadedIndex(
            version=version,
            model=self._model,
            search=search,
            passages=passages,
            node_digests={**bare, **await self._repo.node_digests(project_id)},
            embedded_nodes={p.node_id for p in passages} - missing,
            bare_nodes=set(bare),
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
        index = await self._load(project_id, state, lang)
        user_key = await stored_key(self._settings, self._session, user.id)
        # Everything is read: the connection goes back to the pool before the gateway call.
        await self._session.commit()

        words_current = {node_id for node_id, digest in current.items() if index.node_digests.get(node_id) == digest}
        indexed = {node_id for node_id in words_current if node_id in index.embedded_nodes or node_id in index.bare_nodes}
        opened = self._query_embedder(user_key) if user_key.usable else None
        # No meaning search: the query cannot be embedded, or the passages cannot be (any more).
        unavailable = opened is None or (state is not None and state.embed_note == "no_key")
        query = query.strip()
        hits: list[SearchHit] = []
        dense_failed = False
        if len(query) >= QUERY_MIN_CHARS and index.passages:
            # More than `limit`: hits whose passage was edited away are left out below.
            wanted = min(len(index.passages), 2 * limit)
            if opened is not None:
                async with opened as backend:
                    result = await index.search.search(query, limit=wanted, rerank=False, embedder=backend)
                dense_failed = bool(index.search.embedded.any()) and not result.dense_used
            else:
                result = await index.search.search(query, limit=wanted, rerank=False, dense=False)
            by_id = {node.id: node for node in nodes}
            for hit in result.hits:
                stored = index.passages[hit.passage]
                node = by_id.get(stored.node_id)
                place = locate(node.content_markdown, stored.start, stored.end, stored.raw) if node is not None else None
                if node is None or place is None:
                    continue
                content = node.content_markdown
                start, end = place
                if hit.weak:
                    match: Match = "weak"
                elif hit.meaning:
                    match = "both" if hit.exact else "meaning"
                else:
                    match = "exact" if hit.exact else "partial"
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
                if len(hits) >= limit:
                    break
        if unavailable or dense_failed:
            index_state: IndexState = "unavailable"
        elif len(indexed) < len(current):
            index_state = "building"
        else:
            index_state = "ready"
        return SearchOutcome(results=hits, state=index_state, sections=len(current), indexed=len(indexed))


def runner_query_embedder(runner: "RevisionRunner") -> QueryEmbedder:
    """Query embeddings from the API process, on a fork of the revision
    runner's shared client for the endpoint and key (its own usage ledger, held
    while the request is in flight): the user's key, else the deployment key, a
    dedicated embedding key winning. A query is one short request."""

    def make(key: EmbedKey) -> AbstractAsyncContextManager[EmbeddingBackend] | None:
        try:
            llm = runner.llm_settings(model=None, api_key=key.api_key)
        except (ConfigError, ReviseConfigError) as exc:
            logger.warning("book search: no LLM settings (%s)", exc)
            return None
        llm = dataclasses.replace(llm, timeout_s=min(llm.timeout_s, 15.0), max_retries=0, retry_budget_s=min(llm.retry_budget_s, 5.0))
        endpoint = embed_target(runner.environment, llm)
        if endpoint is None:
            return None

        @contextlib.asynccontextmanager
        async def opened() -> AsyncIterator[EmbeddingBackend]:
            async with interactive_client(llm, MemorySink(), UsageLedger(None), pool=runner.pool) as client:
                yield embedder(client, endpoint)

        return opened()

    return make


def embed_model(env: Mapping[str, str]) -> str:
    """The embedding model of this deployment (vectors are stored per model)."""
    return embedding_endpoint(env, LLMSettings()).model
