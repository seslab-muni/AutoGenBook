"""Bibliographic records of sources (issue #175): the `bibliography` source
job, the record rules shared by the job and the endpoints, and the identifier
lookup behind `POST .../sources/{id}/bibliography/lookup`.

The resolving itself is the engine's (`engine.bibliography`); this module only
decides when it runs, with which settings, and what is stored:

* The job resolves the source's file (identifier lookups, title search, the
  LLM) and stores the record with its status. It never touches a `manual`
  record (a user's) and never replaces a record with none - both enforced by
  one compare-and-set `UPDATE`, so a user's edit during the job always wins.
  Re-queueing the job (`POST .../jobs {kind: "bibliography"}`) re-resolves a
  `verified`, `suggested` or `missing` record; to hand a `manual` record back
  to the resolver, clear it first (`PATCH {bibRecord: null}`).
* A record's CSL `id` is always the source's `kbSourceId`. A job fills the
  legacy free-text `authors`/`year`/`doi`/`url` from its record only where
  they are empty; a record the user enters replaces them.
* The LLM step runs on the project owner's own key, or on the deployment key
  for an owner without one (the migration's backfill too).
"""

from __future__ import annotations

import dataclasses

import hashlib
import hmac
import json
import logging
import os
import time
import uuid
from collections import deque
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from api.application.source_jobs import (
    NO_LLM_KEY_REASON,
    PermanentSourceJobError,
    SourceJobContext,
    SourceJobError,
)
from api.core.errors import NotFound, ServiceUnavailable, TooManyRequests, ValidationFailed
from api.core.secrets import LlmKeyCipher, LlmKeyDecryptError
from api.domain.models import BibStatus, File, Source, attempts_left
from api.infrastructure.cli.book_command import kb_source_id
from api.infrastructure.db.repositories import SqlAlchemyProjectRepository
from api.infrastructure.db.source_repository import SqlAlchemySourceRepository
from engine.bibliography import (
    InvalidIdentifier,
    Resolver,
    ResolveResult,
    UnreadableDocument,
    from_bibtex,
)
from engine.bibliography.csl import item_year, normalize_item
from engine.config import BibSettings, bib_settings_from_env, is_openrouter, kb_ocr_from_env
from engine.errors import ConfigError
from engine.events import MemorySink
from engine.llm.client import LLMClient
from engine.llm.usage import UsageLedger
from engine.retrieval.extract import SUPPORTED_EXTS, Extractor, locator_extent, scan_extractor
from engine.revision import interactive_llm_settings
from engine.spec.language import normalize_language

logger = logging.getLogger(__name__)

KIND = "bibliography"
_PAGED = frozenset({".pdf", ".pptx"})
# The resolver's LLM step is one short extraction call.
_LLM_TIMEOUT_S = 120.0
_MAX_LEGACY_AUTHORS_CHARS = 2000

ResolverFactory = Callable[[BibSettings, LLMClient | None], Resolver]


def default_resolver(settings: BibSettings, llm: LLMClient | None) -> Resolver:
    return Resolver(settings, llm=llm)


def bib_settings(env: Mapping[str, str] | None = None) -> BibSettings:
    """`AUTOGENBOOK_BIB_*` of this process (`engine.config.bib_settings_from_env`)."""
    return bib_settings_from_env(os.environ if env is None else env)


def resolvable(filename: str) -> bool:
    return Path(filename).suffix.lower() in SUPPORTED_EXTS


def legacy_fields(record: Mapping[str, Any]) -> dict[str, str]:
    """The record's authors, year, DOI and URL for the legacy free-text
    columns; a field the record lacks is left out (never blanked)."""
    fields: dict[str, str] = {}
    names = record.get("author") or record.get("editor") or []
    authors = "; ".join(
        name.get("literal") or ", ".join(p for p in (name.get("family"), name.get("given")) if p)
        for name in names
        if isinstance(name, Mapping)
    )
    if authors:
        fields["authors"] = authors[:_MAX_LEGACY_AUTHORS_CHARS]
    year = item_year(record)
    if year is not None and 1000 <= year <= 9999:
        fields["year"] = str(year)
    for column, variable in (("doi", "DOI"), ("url", "URL")):
        if record.get(variable):
            fields[column] = str(record[variable])
    return fields


UNANSWERED = "bibliographic services did not answer"
# Issue #481: no usable LLM key for the person the job is for, so no model read the file.
NO_KEY_NOTE = "no usable LLM API key to read the file with"
# Why a job that found no record left the source `missing`: the job result's `reason` (a code the
# Sources dialog picks its icon by) and `note` (its wording). Scans (issue #401): what the reading of
# the file's pages gave (`engine.bibliography.document.Reading`).
READING_NOTES: dict[str, tuple[str, str]] = {
    "scan": ("scan", "a scan without a text layer, and OCR is off"),
    "ocr-failed": ("ocr_failed", "OCR failed on a page of the scan"),
    "ocr-language": ("ocr_language", "the scan was read without an OCR model for the book's language"),
}


class BibliographyJob:
    """The `bibliography` source-job kind (`api.application.source_jobs`)."""

    kind = KIND

    def __init__(
        self,
        *,
        resolver_factory: ResolverFactory = default_resolver,
        env: Mapping[str, str] | None = None,
    ) -> None:
        self._resolver_factory = resolver_factory
        self._env = env

    def applies_to(self, source: Source, file: File) -> bool:
        return resolvable(file.filename)

    async def run(self, ctx: SourceJobContext) -> dict[str, Any]:
        if ctx.source.bib_status is BibStatus.manual:
            # The record is the user's (typed, confirmed, or imported from their library, issue
            # #375) and is never re-resolved; the file's pages are still counted.
            if ctx.source.locator_count is None:
                async with ctx.download() as path:
                    await self._count_locators(ctx, path)
            return {"skipped": "manual"}
        env = os.environ if self._env is None else self._env
        try:
            settings = bib_settings(env)
        except ConfigError as exc:
            logger.error("bibliography job %s: %s", ctx.job.id, exc)
            raise PermanentSourceJobError("bibliographic lookups are misconfigured") from exc
        usable, api_key = await self._payer_key(ctx)
        keyless = not usable or (api_key is None and ctx.settings.llm_key_policy == "required")
        llm = None if keyless else await self._llm(ctx, env, api_key)
        try:
            result = await self._resolve(ctx, settings, llm, env)
        finally:
            if llm is not None:
                await llm.aclose()
        if llm is not None and (used := llm.in_place_of(llm.settings.mini_model)) != llm.settings.mini_model:
            # The deployment's setting is the one to fix; the project's model read the record meanwhile.
            logger.warning(
                "bibliography job %s: the LLM endpoint does not offer AUTOGENBOOK_LLM_MINI_MODEL %r; "
                "the project's model %r read the record in its place",
                ctx.job.id, llm.settings.mini_model, used,
            )
        if result.record is not None and not result.record.get("title"):
            result.record, result.status, result.source = None, "missing", None
        reason = note = None
        if result.record is None and result.lookup_errors:
            # A service that is down, rate-limited or out of budget proves nothing about the file:
            # retried with backoff while attempts remain; the last one leaves the source `missing`
            # (so the user is asked for the record) with the reason kept on the job.
            logger.info("bibliography job %s: lookups failed: %s", ctx.job.id, result.lookup_errors)
            if attempts_left(ctx.job.attempts, ctx.job.max_attempts):
                raise SourceJobError(UNANSWERED)
            reason, note = "lookups_unanswered", UNANSWERED
        elif result.record is None and result.reading in READING_NOTES:
            reason, note = READING_NOTES[result.reading]
            if result.reading == "ocr-failed" and attempts_left(ctx.job.attempts, ctx.job.max_attempts):
                # Tesseract may fail for a passing reason (memory, a killed process): retried with
                # backoff like an unanswered lookup; the last attempt keeps the reason.
                raise SourceJobError(note)
        elif result.record is None and keyless:
            # The file's pages were not read by a model (issue #481): the source says why.
            reason, note = NO_LLM_KEY_REASON, NO_KEY_NOTE
        async with ctx.session() as session:
            stored = await SqlAlchemySourceRepository(session).store_resolved_bibliography(
                ctx.project_id,
                ctx.source.id,
                record=result.record,
                status=BibStatus(result.status),
                bib_source=result.source,
                legacy=legacy_fields(result.record) if result.record is not None else {},
            )
        return {
            "status": result.status,
            "source": result.source,
            "stored": stored,
            "identifiers": result.identifiers,
            **({"reason": reason, "note": note} if note else {}),
        }

    async def _resolve(
        self, ctx: SourceJobContext, settings: BibSettings, llm: LLMClient | None, env: Mapping[str, str]
    ) -> ResolveResult:
        record_id = kb_source_id(ctx.source.id, ctx.file.filename)
        scans = await self._scans(ctx, env)
        try:
            async with ctx.download() as path, self._resolver_factory(settings, llm) as resolver:
                await self._count_locators(ctx, path)
                return await resolver.resolve_file(path, id=record_id, scans=scans)
        except UnreadableDocument as exc:
            raise PermanentSourceJobError("the file could not be read") from exc

    @staticmethod
    async def _scans(ctx: SourceJobContext, env: Mapping[str, str]) -> Extractor | None:
        """What OCRs a scan's pages: the options a run's KB build reads the project's sources with
        (`AUTOGENBOOK_KB_OCR*`, the project's language) and its cache (`KB_EXTRACT_CACHE_DIR`), so
        the pages OCR'd here are not read again when a run builds its knowledge base (issue #401).
        A project without a language reads scans as English, as `ocr_languages` does."""
        ocr, ocr_setting = kb_ocr_from_env(env)
        if not ocr:
            return None
        async with ctx.session() as session:
            project = await SqlAlchemyProjectRepository(session).get(ctx.project_id)
        language = normalize_language(project.language or "") if project is not None else ""
        cache_dir = ctx.settings.kb_extract_cache_dir
        return scan_extractor(
            ocr=True, ocr_setting=ocr_setting, language=language or None, cache_dir=Path(cache_dir) if cache_dir else None
        )

    @staticmethod
    async def _count_locators(ctx: SourceJobContext, path: Path) -> None:
        extent = await ctx.run_sync(locator_extent, path)
        # 0 for formats without pages (DOCX, Markdown, text); None when a paged file could not
        # be read.
        count = extent[1] if extent else (None if path.suffix.lower() in _PAGED else 0)
        async with ctx.session() as session:
            await SqlAlchemySourceRepository(session).set_locator_count(ctx.project_id, ctx.source.id, count)

    async def _llm(self, ctx: SourceJobContext, env: Mapping[str, str], api_key: str | None) -> LLMClient | None:
        """The resolver's model: the deployment's endpoint and mini model with
        `api_key`, the key of the person the job is for (`SourceJobContext.payer`)
        when they stored one (as their runs do), else (None) the deployment key -
        the caller has checked that one is usable under `LLM_KEY_POLICY`. The
        project's model is the main one, which reads the record when the
        endpoint does not offer the mini model (issue #433). None (the LLM step
        is skipped, lookups still run) when the deployment has no model to ask."""
        effort = (env.get("AUTOGENBOOK_LLM_REASONING_EFFORT") or "").strip().lower() or None
        try:
            try:
                llm_settings = interactive_llm_settings(
                    env, api_key=api_key, timeout_s=_LLM_TIMEOUT_S, reasoning_effort=effort
                )
            except ConfigError:  # a malformed effort falls back to "not sent"
                llm_settings = interactive_llm_settings(env, api_key=api_key, timeout_s=_LLM_TIMEOUT_S)
        except ConfigError as exc:
            logger.warning("bibliography job %s: no LLM step (%s)", ctx.job.id, exc)
            return None
        if not llm_settings.api_key and is_openrouter(llm_settings.base_url):
            return None
        async with ctx.session() as session:
            project = await SqlAlchemyProjectRepository(session).get(ctx.project_id)
        if project is not None and project.llm_model:
            llm_settings = dataclasses.replace(llm_settings, model=project.llm_model)
        return LLMClient(llm_settings, ledger=UsageLedger(None), sink=MemorySink(), concurrency=1)

    async def _payer_key(self, ctx: SourceJobContext) -> tuple[bool, str | None]:
        """`(usable, key)`: the payer's own key, or None for the deployment
        key; not usable when the payer stored a key that no longer decrypts
        (runs and revisions refuse then; this job skips its LLM step rather
        than fall back to the deployment key)."""
        cipher = LlmKeyCipher.from_settings(ctx.settings)
        if cipher is None:
            return True, None
        payer = await ctx.payer()
        if payer is None or not payer.llm_api_key_encrypted:
            return True, None
        try:
            return True, cipher.decrypt(payer.llm_api_key_encrypted)
        except LlmKeyDecryptError:
            logger.warning("bibliography job %s: the payer's stored LLM key does not decrypt; no LLM step", ctx.job.id)
            return False, None


async def lookup(
    resolver: Resolver,
    *,
    record_id: str,
    doi: str | None = None,
    isbn: str | None = None,
    arxiv: str | None = None,
    bibtex: str | None = None,
) -> ResolveResult:
    """The record for one pasted identifier or BibTeX entry, not stored.
    `ValidationFailed` for a malformed one, `NotFound` when the service knows
    none, `ServiceUnavailable` when lookups are off or the service failed."""
    if bibtex is not None:
        try:
            return from_bibtex(bibtex, id=record_id)
        except ValueError as exc:
            raise ValidationFailed(str(exc), code="invalid_bibtex") from exc
    if not resolver.settings.lookup:
        raise ServiceUnavailable("bibliographic lookups are disabled", code="bib_lookup_disabled")
    try:
        if doi is not None:
            result = await resolver.from_doi(doi, id=record_id)
        elif isbn is not None:
            result = await resolver.from_isbn(isbn, id=record_id)
        elif arxiv is not None:
            result = await resolver.from_arxiv(arxiv, id=record_id)
        else:  # pragma: no cover - the request schema requires exactly one
            raise ValidationFailed("give one of doi, isbn, arxiv, bibtex")
    except InvalidIdentifier as exc:
        raise ValidationFailed(str(exc), code="invalid_identifier") from exc
    if result.record is None:
        if result.lookup_errors:
            logger.info("bibliography lookup failed: %s", result.lookup_errors)
            raise ServiceUnavailable(
                "the bibliographic service did not answer; try again later",
                code="bib_lookup_unavailable",
            )
        raise NotFound("no bibliographic record was found for this identifier", code="bib_record_not_found")
    return result


# A record an identifier lookup returned and the user saved unchanged stays `verified` (its
# `bibSource` the identifier kind): the lookup hands out a token over the record it returned, and
# `PATCH` checks the saved record against it. BibTeX entries are the user's own (`manual`).
LOOKUP_SOURCES = frozenset({"doi", "isbn", "arxiv"})


def _record_mac(secret: str, record_id: str, source: str, item: Mapping[str, Any]) -> str:
    canonical = json.dumps(normalize_item(item, id=record_id), sort_keys=True, ensure_ascii=False)
    message = "\0".join(("bib-lookup", record_id, source, canonical)).encode("utf-8")
    return hmac.new(secret.encode("utf-8"), message, hashlib.sha256).hexdigest()


def lookup_token(secret: str, record_id: str, item: Mapping[str, Any], source: str | None) -> str | None:
    """The token a verified lookup result carries (None for anything else)."""
    if source not in LOOKUP_SOURCES:
        return None
    return f"{source}.{_record_mac(secret, record_id, source, item)}"


def verified_lookup_source(secret: str, record_id: str, item: Mapping[str, Any], token: str) -> str | None:
    """The identifier kind when `item` is exactly the record `token` was issued for."""
    source, _, mac = token.partition(".")
    if source not in LOOKUP_SOURCES or not mac:
        return None
    return source if hmac.compare_digest(mac, _record_mac(secret, record_id, source, item)) else None


class LookupLimiter:
    """At most `per_minute` identifier lookups per user in any 60 s, counted
    per API process (each replica keeps its own window); a lookup reaches
    outside services, which rate-limit the deployment as a whole."""

    WINDOW_S = 60.0

    def __init__(self, per_minute: int, *, clock: Callable[[], float] = time.monotonic) -> None:
        self.per_minute = per_minute
        self._clock = clock
        self._calls: dict[uuid.UUID, deque[float]] = {}

    def acquire(self, user_id: uuid.UUID) -> None:
        now = self._clock()
        calls = self._calls.setdefault(user_id, deque())
        while calls and now - calls[0] >= self.WINDOW_S:
            calls.popleft()
        if len(calls) >= self.per_minute:
            raise TooManyRequests(
                f"at most {self.per_minute} bibliographic lookups a minute; try again shortly",
                code="too_many_lookups",
            )
        calls.append(now)
        for other in [uid for uid, times in self._calls.items() if not times or now - times[-1] >= self.WINDOW_S]:
            del self._calls[other]


class LookupResolver:
    """The API process's one resolver for identifier lookups (one HTTP
    client, created on first use, closed at shutdown)."""

    def __init__(self) -> None:
        self._resolver: Resolver | None = None

    def get(self) -> Resolver:
        if self._resolver is None:
            try:
                settings = bib_settings()
            except ConfigError as exc:
                raise ServiceUnavailable(
                    "bibliographic lookups are misconfigured", code="bib_lookup_disabled"
                ) from exc
            self._resolver = default_resolver(settings, None)
        return self._resolver

    async def aclose(self) -> None:
        if self._resolver is not None:
            await self._resolver.aclose()
            self._resolver = None
