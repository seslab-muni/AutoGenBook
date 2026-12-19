"""The resolver's only way out: a small, SSRF-safe, polite HTTP client.

- Fixed host allow-list (`ALLOWED_HOSTS`), https only, default port, no
  user-info. URLs are built here (`build_url`) from validated identifiers and
  percent-quoted path segments and query values; a URL that does not pass
  `check_url` is never requested.
- Redirects are followed by hand (at most `MAX_REDIRECTS`), and only to
  allow-listed hosts: doi.org hands content negotiation to the registration
  agency (Crossref, DataCite via data.crosscite.org, mEDRA, JaLC); anything
  else is refused.
- Short timeouts (connect 3 s, read 8 s), a response size cap, at most
  `MAX_ATTEMPTS` attempts on 429/5xx/timeouts honouring `Retry-After`, and
  an overall deadline per lookup (`GET_DEADLINE_S`).
- A per-host minimum interval between requests, shared by every client in
  the process (several resolver jobs must not add up to a burst).
- An on-disk JSON cache keyed by the final request (URL + Accept): answers
  (200) and definite misses (404/410) are kept, transient failures never.
- User-Agent `AutoGenBook/<version> (+<repo>)`, with `mailto:<contact>` only
  when `BibSettings.contact` is set.
- `BibSettings.lookup=False` refuses every request (`LookupDisabled`).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Mapping
from urllib.parse import parse_qsl, quote, urlencode, urljoin, urlsplit, urlunsplit

import httpx

from engine import __version__
from engine.config import BibSettings
from engine.llm.retry import backoff_seconds, retry_after_seconds
from engine.util.fs import atomic_write_json

REPO_URL = "https://github.com/seslab-muni/AutoGenBook"
ALLOWED_HOSTS: frozenset[str] = frozenset({
    "doi.org",
    # doi.org content negotiation redirects to the registration agency:
    "api.crossref.org", "data.crosscite.org", "data.medra.org", "japanlinkcenter.org",
    "openlibrary.org",
    "export.arxiv.org",
    "api.openalex.org",
})
MIN_INTERVAL_S: Mapping[str, float] = {"export.arxiv.org": 3.0}
DEFAULT_INTERVAL_S = 1.0
TIMEOUT = httpx.Timeout(8.0, connect=3.0)
MAX_REDIRECTS = 3
MAX_ATTEMPTS = 3
MAX_RETRY_WAIT_S = 8.0  # a longer Retry-After is a failed lookup (retried by the caller later)
GET_DEADLINE_S = 20.0  # one lookup, queueing, redirects and retries included
MAX_QUEUE_WAIT_S = 15.0  # fail fast instead of queueing behind other jobs for longer
MAX_BODY_BYTES = 4 << 20
CACHE_TTL_S = 90 * 86400
MISS_TTL_S = 7 * 86400
_TRANSIENT = {408, 425, 429, 500, 502, 503, 504}
_MISS = {400, 404, 410}


class LookupFailed(Exception):
    """A lookup could not be answered (network, refusal, server trouble).
    Never cached: a later attempt may succeed."""


class LookupDisabled(LookupFailed):
    """Lookups are switched off (`AUTOGENBOOK_BIB_LOOKUP=0` / `--no-bib-lookup`)."""


class UnsafeUrl(LookupFailed):
    """A URL or redirect target outside the allow-list (never requested)."""


def check_url(url: str) -> str:
    """`url` if it is https on an allow-listed host with the default port and
    no user-info; else `UnsafeUrl`."""
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.hostname not in ALLOWED_HOSTS or parts.username or parts.password:
        raise UnsafeUrl(f"refused URL outside the allow-list: {url[:120]}")
    if parts.port not in (None, 443) or parts.netloc.lower() not in {parts.hostname, f"{parts.hostname}:443"}:
        raise UnsafeUrl(f"refused URL outside the allow-list: {url[:120]}")
    return url


def build_url(host: str, *segments: str, query: Mapping[str, str] | None = None) -> str:
    """`https://<host>/<seg>/<seg>?<query>` with every segment fully
    percent-quoted: an identifier is always exactly one segment (a DOI's `/`
    becomes `%2F`, which doi.org accepts), so it can never add a path level,
    a query or a fragment."""
    if any(segment in {"", ".", ".."} for segment in segments):
        raise UnsafeUrl("empty or relative path segment")
    path = "/".join(quote(segment, safe="") for segment in segments)
    url = f"https://{host}/{path}"
    if query:
        url += "?" + urlencode(query, quote_via=quote)
    return check_url(url)


@dataclass(frozen=True)
class Response:
    status: int  # 200, or a definite miss (400/404/410)
    text: str
    url: str  # final URL after redirects
    cached: bool = False

    @property
    def ok(self) -> bool:
        return self.status == 200

    def json(self) -> object:
        return json.loads(self.text)


class _HostPacer:
    """Per-host minimum interval, process-wide and event-loop agnostic: each
    request reserves the next free slot for its host and sleeps until it."""

    _lock = threading.Lock()
    _next: dict[str, float] = {}

    @classmethod
    def reserve(cls, host: str, interval: float, now: float, max_wait: float = float("inf")) -> float | None:
        """Seconds to wait for the reserved slot, or None (nothing reserved)
        when the next free slot is more than `max_wait` away."""
        with cls._lock:
            slot = max(now, cls._next.get(host, 0.0))
            if slot - now > max_wait:
                return None
            cls._next[host] = slot + interval
            return slot - now


class BibHttp:
    def __init__(
        self,
        settings: BibSettings,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], object] = asyncio.sleep,
        pace: bool = True,
    ) -> None:
        self.settings = settings
        self.cache_dir = settings.cache_dir / "http" if settings.cache_dir else None
        agent = f"AutoGenBook/{__version__} (+{REPO_URL}"
        agent += f"; mailto:{settings.contact})" if settings.contact else ")"
        self._client = httpx.AsyncClient(
            transport=transport, timeout=TIMEOUT, follow_redirects=False, headers={"User-Agent": agent},
            trust_env=False,
        )
        self._clock = clock
        self._sleep = sleep
        self._pace = pace
        self.requests = 0  # network requests made (cache hits excluded)
        self.cache_hits = 0

    async def aclose(self) -> None:
        await self._client.aclose()

    async def __aenter__(self) -> "BibHttp":
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.aclose()

    # ----------------------------------------------------------------- cache
    def _cache_path(self, url: str, accept: str) -> Path | None:
        if self.cache_dir is None:
            return None
        key = hashlib.sha256(f"{accept}\n{url}".encode("utf-8")).hexdigest()
        return self.cache_dir / key[:2] / f"{key}.json"

    def _cache_get(self, path: Path | None) -> Response | None:
        if path is None or not path.exists():
            return None
        try:
            entry = json.loads(path.read_text(encoding="utf-8"))
            age = time.time() - float(entry["fetched_at"])
            status = int(entry["status"])
            if age > (CACHE_TTL_S if status == 200 else MISS_TTL_S):
                return None
            return Response(status, str(entry["text"]), str(entry["url"]), cached=True)
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def _cache_put(self, path: Path | None, response: Response) -> None:
        if path is None:
            return
        try:
            atomic_write_json(path, {"url": response.url, "status": response.status, "text": response.text, "fetched_at": time.time()}, indent=None)
        except OSError:
            pass  # a cache may only make lookups cheaper, never fail them

    # ------------------------------------------------------------------- get
    async def get(self, url: str, *, accept: str = "application/json", secret_query: Mapping[str, str] | None = None) -> Response:
        """GET an allow-listed URL. Returns 200 or a definite miss (400/404/410);
        raises `LookupFailed` (or a subclass) for everything else, including
        when the whole exchange (queueing for the host, redirects, retries)
        takes longer than `GET_DEADLINE_S`.
        `secret_query` (an API key) is sent with the first request only and
        never becomes part of the cache key, the cache file, a redirect target
        or a message."""
        if not self.settings.lookup:
            raise LookupDisabled("bibliographic lookups are disabled")
        check_url(url)
        cache_path = self._cache_path(url, accept)
        cached = await asyncio.to_thread(self._cache_get, cache_path)
        if cached is not None:
            self.cache_hits += 1
            return cached
        try:
            async with asyncio.timeout(GET_DEADLINE_S):
                response = await self._exchange(url, accept, secret_query or {})
        except TimeoutError:
            raise LookupFailed(f"no answer from {urlsplit(url).hostname} within {GET_DEADLINE_S:g} s") from None
        await asyncio.to_thread(self._cache_put, cache_path, response)
        return response

    async def _exchange(self, url: str, accept: str, secret: Mapping[str, str]) -> Response:
        current = url
        for _hop in range(MAX_REDIRECTS + 1):
            status, text, location = await self._fetch(current, accept, secret if current == url else None)
            if status in {301, 302, 303, 307, 308}:
                if not location:
                    raise LookupFailed(f"redirect without a location from {urlsplit(current).hostname}")
                current = check_url(_without_params(urljoin(current, location), secret))
                continue
            if status == 200 or status in _MISS:
                return Response(status, text if status == 200 else "", current)
            raise LookupFailed(f"HTTP {status} from {urlsplit(current).hostname}")
        raise LookupFailed(f"too many redirects from {urlsplit(url).hostname}")

    async def _fetch(self, url: str, accept: str, params: Mapping[str, str] | None = None) -> tuple[int, str, str | None]:
        host = urlsplit(url).hostname or ""
        for attempt in range(MAX_ATTEMPTS):
            if self._pace:
                wait = _HostPacer.reserve(host, MIN_INTERVAL_S.get(host, DEFAULT_INTERVAL_S), self._clock(), MAX_QUEUE_WAIT_S)
                if wait is None:
                    raise LookupFailed(f"too many lookups queued for {host}")
                if wait > 0:
                    await self._sleep(wait)
            self.requests += 1
            # (httpx's `params=` would replace the URL's query, not extend it)
            target = f"{url}{'&' if '?' in url else '?'}{urlencode(params, quote_via=quote)}" if params else url
            try:
                status, retry_after, location, body = await self._send(target, accept, host)
                error = False
            except httpx.TimeoutException:
                status, retry_after, location, body, error = -1, None, None, b"", True
            except httpx.HTTPError as exc:
                # `from None`: httpx's message can carry the request URL, and with it a secret parameter
                raise LookupFailed(f"{type(exc).__name__} talking to {host}") from None
            if not error and status not in _TRANSIENT:
                return status, body.decode("utf-8", errors="replace"), location
            if attempt + 1 < MAX_ATTEMPTS and (retry_after is None or retry_after <= MAX_RETRY_WAIT_S):
                await self._sleep(min(MAX_RETRY_WAIT_S, backoff_seconds(attempt, base=2.0, retry_after=retry_after)))
                continue
            raise LookupFailed(f"{'timeout' if error else f'HTTP {status}'} from {host}")
        raise LookupFailed(f"no answer from {host}")  # pragma: no cover - loop always returns or raises

    async def _send(self, target: str, accept: str, host: str) -> tuple[int, float | None, str | None, bytes]:
        """One request; the body is read only for a 200 and never beyond
        `MAX_BODY_BYTES` (checked against Content-Length first, then while
        decompressed chunks arrive)."""
        async with self._client.stream("GET", target, headers={"Accept": accept}) as resp:
            status = resp.status_code
            retry_after = retry_after_seconds(response=resp)
            location = resp.headers.get("location")
            body = bytearray()
            if status == 200:
                declared = resp.headers.get("content-length", "")
                if declared.isdigit() and int(declared) > MAX_BODY_BYTES:
                    raise LookupFailed(f"response from {host} exceeds {MAX_BODY_BYTES} bytes")
                async for chunk in resp.aiter_bytes():
                    body += chunk
                    if len(body) > MAX_BODY_BYTES:
                        raise LookupFailed(f"response from {host} exceeds {MAX_BODY_BYTES} bytes")
            return status, retry_after, location, bytes(body)


def _without_params(url: str, secret: Mapping[str, str]) -> str:
    """`url` minus any query parameter named like a secret one (a server that
    echoes the API key into a redirect must not get it into the cache)."""
    if not secret:
        return url
    parts = urlsplit(url)
    kept = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k not in secret]
    return urlunsplit(parts._replace(query=urlencode(kept, quote_via=quote)))
