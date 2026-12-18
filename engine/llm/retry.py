"""Transient-error classification and backoff (jittered, honouring Retry-After).

Two kinds of transient failure are retried differently (`LLMClient._call`):

- *Unavailable* (`UNAVAILABLE_STATUS`: 429, 503 and the gateway errors) answers
  fast and says "not now": the request is retried with backoff for a
  wall-clock budget (`LLMSettings.retry_budget_s`), however many attempts
  that takes. A shared endpoint with unpublished limits can stay saturated
  for minutes while other clients hold its slots.
- Everything else transient (timeouts, connection errors, 408/409/425/500)
  is retried a bounded number of times (`LLMSettings.max_retries`): a request
  that timed out once is expensive to repeat.
"""

from __future__ import annotations

import email.utils
import random
import re
import time
from datetime import datetime, timezone
from typing import Any

import httpx

# 408 request timeout, 409/425 transient conflicts some gateways use, 429 rate
# limit, 5xx server/gateway errors (including Cloudflare's 52x).
TRANSIENT_STATUS = {408, 409, 425, 429, 500, 502, 503, 504, 520, 521, 522, 523, 524, 529}
# The endpoint is saturated: these lower the adaptive concurrency limit.
THROTTLE_STATUS = {429, 503}
# Retried for the time budget rather than a count.
UNAVAILABLE_STATUS = THROTTLE_STATUS | {502, 504, 520, 521, 522, 523, 524, 529}
MAX_RETRY_AFTER_S = 120.0

# LiteLLM-style 429 bodies (the e-INFRA gateway): "Limit type: max_parallel_requests.
# Current limit: 4, Remaining: 0. Limit resets at: 2026-10-07 16:02:48 UTC".
_RESETS_AT_RE = re.compile(r"Limit resets at:\s*(\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2})(?:\.\d+)?\s*(?:UTC|Z|\+00:00)", re.IGNORECASE)
_PARALLEL_LIMIT_RE = re.compile(r"max_parallel_requests\W+Current limit:\s*(\d+)", re.IGNORECASE)


def status_of(exc: BaseException) -> int | None:
    status = getattr(exc, "status_code", None)
    if isinstance(status, int):
        return status
    response = getattr(exc, "response", None)
    if isinstance(response, httpx.Response):
        return response.status_code
    return None


def is_transient(exc: BaseException) -> bool:
    import openai

    if isinstance(exc, (openai.APITimeoutError, openai.APIConnectionError)):
        return True
    if isinstance(exc, (httpx.TimeoutException, httpx.TransportError)):
        return True
    status = status_of(exc)
    return status in TRANSIENT_STATUS if status is not None else False


def is_unavailable(exc: BaseException) -> bool:
    """Throttled or a gateway error: retried for the time budget."""
    return status_of(exc) in UNAVAILABLE_STATUS


def _error_text(exc: BaseException) -> str:
    """The error message plus the response body, where the gateway puts its
    limit details (the SDK's message usually embeds the body already)."""
    parts = [str(exc)]
    response = getattr(exc, "response", None)
    if isinstance(response, httpx.Response):
        try:
            parts.append(response.text[:4000])
        except (httpx.ResponseNotRead, UnicodeDecodeError):
            pass
    return "\n".join(parts)


def retry_after_seconds(exc: BaseException | None = None, response: Any = None, *, now: float | None = None) -> float | None:
    """`Retry-After` (seconds or HTTP date) or `retry-after-ms`, else the
    `Limit resets at: <UTC>` of a LiteLLM-style body; capped. A reset time
    that has already passed gives no hint (None), never an immediate retry."""
    if response is None and exc is not None:
        response = getattr(exc, "response", None)
    now = time.time() if now is None else now
    headers = getattr(response, "headers", None) or {}
    ms = headers.get("retry-after-ms")
    if ms:
        try:
            return min(MAX_RETRY_AFTER_S, max(0.0, float(ms) / 1000.0))
        except ValueError:
            pass
    value = headers.get("retry-after")
    if value:
        try:
            return min(MAX_RETRY_AFTER_S, max(0.0, float(value)))
        except ValueError:
            pass
        try:
            when = email.utils.parsedate_to_datetime(value)
        except (TypeError, ValueError):
            when = None
        if when is not None:
            return min(MAX_RETRY_AFTER_S, max(0.0, when.timestamp() - now))
    if exc is None:
        return None
    match = _RESETS_AT_RE.search(_error_text(exc))
    if match is None:
        return None
    try:
        reset = datetime.fromisoformat(match.group(1).replace(" ", "T")).replace(tzinfo=timezone.utc)
    except ValueError:
        return None
    wait = reset.timestamp() - now
    return min(MAX_RETRY_AFTER_S, wait) if wait > 0 else None


def gateway_parallel_limit(exc: BaseException) -> int | None:
    """The gateway's own parallel-request limit when a 429 names it
    (`Limit type: max_parallel_requests. Current limit: N`)."""
    match = _PARALLEL_LIMIT_RE.search(_error_text(exc))
    if match is None:
        return None
    value = int(match.group(1))
    return value if value >= 1 else None


def backoff_seconds(attempt: int, *, base: float = 1.0, cap: float = 60.0, retry_after: float | None = None, rng: random.Random | None = None) -> float:
    """Exponential backoff with equal jitter. `Retry-After` is a lower bound
    (plus up to 10 % jitter so simultaneous waiters do not return together):
    a gateway that keeps answering `Retry-After: 0` is not hammered."""
    rng = rng or random
    delay = min(cap, base * (2 ** attempt))
    delay = delay / 2 + rng.random() * delay / 2
    if retry_after is not None:
        delay = max(delay, retry_after * (1.0 + 0.1 * rng.random()))
    return delay
