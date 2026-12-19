"""Tests for `GET /api/v1/system/models` (issue #128): the model-discovery endpoint behind the
project-settings/start-run model pickers. `ModelCatalog` is stubbed via `get_model_catalog`'s
dependency override (the same pattern `get_file_storage` uses elsewhere) so these never make a
real network call.
"""

from __future__ import annotations

import asyncio
import io
import json
import urllib.error

import pytest
from httpx import AsyncClient

from api.domain.models import LlmModelInfo
from api.infrastructure.llm import model_catalog
from api.infrastructure.llm.model_catalog import CachingModelCatalog, UrllibModelCatalog
from api.presentation.deps import get_model_catalog


class _StubCatalog:
    def __init__(self, items: list[LlmModelInfo] | None = None, error: Exception | None = None):
        self._items = items or []
        self._error = error
        self.calls = 0

    async def list_models(self) -> list[LlmModelInfo]:
        self.calls += 1
        if self._error is not None:
            raise self._error
        return self._items


async def test_list_models_returns_catalog_items(app, authed_client: AsyncClient) -> None:
    catalog = _StubCatalog(
        items=[
            LlmModelInfo(id="openai/gpt-5-mini", name="GPT-5 mini"),
            LlmModelInfo(id="anthropic/claude-3.5-sonnet"),
        ]
    )
    app.dependency_overrides[get_model_catalog] = lambda: catalog

    response = await authed_client.get("/api/v1/system/models")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["warning"] is None
    assert body["items"] == [
        {"id": "openai/gpt-5-mini", "name": "GPT-5 mini"},
        {"id": "anthropic/claude-3.5-sonnet", "name": None},
    ]


async def test_list_models_degrades_to_empty_list_with_warning_on_error(
    app, authed_client: AsyncClient
) -> None:
    app.dependency_overrides[get_model_catalog] = lambda: _StubCatalog(
        error=RuntimeError("endpoint unreachable")
    )

    response = await authed_client.get("/api/v1/system/models")

    # Never a 5xx (issue #128's acceptance criteria) - a network/HTTP/parse failure degrades to
    # an empty list plus a warning instead.
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["items"] == []
    assert body["warning"]


async def test_list_models_sanitizes_a_warning_that_looks_like_it_carries_a_url(
    app, authed_client: AsyncClient
) -> None:
    app.dependency_overrides[get_model_catalog] = lambda: _StubCatalog(
        error=RuntimeError("could not reach https://openrouter.ai/api/v1/models: timed out")
    )

    response = await authed_client.get("/api/v1/system/models")

    assert response.status_code == 200, response.text
    warning = response.json()["warning"]
    assert warning is not None
    assert "openrouter.ai" not in warning


async def test_list_models_requires_auth(client: AsyncClient) -> None:
    response = await client.get("/api/v1/system/models")
    assert response.status_code == 401


async def test_caching_model_catalog_serves_cached_result_within_ttl() -> None:
    now = [0.0]
    inner = _StubCatalog(items=[LlmModelInfo(id="openai/gpt-5-mini")])
    caching = CachingModelCatalog(inner, ttl_s=300.0, clock=lambda: now[0])

    first = await caching.list_models()
    now[0] = 100.0
    second = await caching.list_models()

    assert first == second
    assert inner.calls == 1


async def test_caching_model_catalog_refetches_after_ttl_expires() -> None:
    now = [0.0]
    inner = _StubCatalog(items=[LlmModelInfo(id="openai/gpt-5-mini")])
    caching = CachingModelCatalog(inner, ttl_s=300.0, clock=lambda: now[0])

    await caching.list_models()
    now[0] = 301.0
    await caching.list_models()

    assert inner.calls == 2


async def test_caching_model_catalog_never_caches_a_failure() -> None:
    inner = _StubCatalog(error=RuntimeError("boom"))
    caching = CachingModelCatalog(inner, ttl_s=300.0, clock=lambda: 0.0)

    for _ in range(3):
        try:
            await caching.list_models()
        except RuntimeError:
            pass

    # Every call actually re-hit the inner catalog - a failure is never cached, so the endpoint
    # (and the deployment it's calling) gets to recover without waiting out the TTL.
    assert inner.calls == 3


async def test_caching_model_catalog_coalesces_concurrent_cache_misses() -> None:
    # Issue #128 review, fix 10: N requests landing while the cache is cold/expired should
    # produce exactly one upstream `list_models()` call, not N racing ones. `_StubCatalog` alone
    # wouldn't actually exercise the race (each call completes synchronously before the next
    # ever starts) - a real `asyncio.sleep` in `list_models` forces every concurrent caller to
    # actually be in flight at once, the way concurrent requests to the real inner catalog's
    # blocking `GET /models` (off the event loop via `run_in_threadpool`) would be.
    class _SlowStubCatalog(_StubCatalog):
        async def list_models(self) -> list[LlmModelInfo]:
            self.calls += 1
            await asyncio.sleep(0.02)
            return self._items

    inner = _SlowStubCatalog(items=[LlmModelInfo(id="openai/gpt-5-mini")])
    caching = CachingModelCatalog(inner, ttl_s=300.0, clock=lambda: 0.0)

    results = await asyncio.gather(*(caching.list_models() for _ in range(5)))

    assert inner.calls == 1
    assert all(result == results[0] for result in results)


def _fake_urlopen(responses: dict[str, object]):
    """`urlopen` stand-in: JSON per URL suffix, HTTP 404 for anything else."""

    def urlopen(request, timeout=None):  # noqa: ARG001 - urllib's signature
        for suffix, payload in responses.items():
            if request.full_url.endswith(suffix):
                return io.BytesIO(json.dumps(payload).encode())
        raise urllib.error.HTTPError(request.full_url, 404, "Not Found", hdrs=None, fp=None)

    return urlopen


_MODELS = {"data": [{"id": "glm-5.3"}, {"id": "qwen3-embedding-4b"}, {"id": "qwen3-reranker-4b"}, {"id": "whisper-large-v3"}]}


def test_urllib_catalog_hides_what_a_litellm_gateway_declares_non_chat(monkeypatch: pytest.MonkeyPatch) -> None:
    info = {"data": [
        {"model_name": "glm-5.3", "model_info": {"capabilities": ["chat", "tools"]}},
        {"model_name": "qwen3-embedding-4b", "model_info": {"mode": "embedding"}},
        {"model_name": "qwen3-reranker-4b", "model_info": {"mode": "rerank"}},
        {"model_name": "whisper-large-v3", "model_info": {"mode": "audio_transcription"}},
    ]}
    monkeypatch.setattr(model_catalog.urllib.request, "urlopen", _fake_urlopen({"/v1/models": _MODELS, "/v1/model/info": info}))

    models = UrllibModelCatalog(settings=None)._fetch_sync("https://gw.example/v1", "key")  # type: ignore[arg-type]

    assert [m.id for m in models] == ["glm-5.3"]


def test_urllib_catalog_keeps_every_model_without_model_info(monkeypatch: pytest.MonkeyPatch) -> None:
    # OpenRouter, LM Studio: no `/model/info` (404) - nothing can be told apart, nothing is hidden.
    monkeypatch.setattr(model_catalog.urllib.request, "urlopen", _fake_urlopen({"/v1/models": _MODELS}))

    models = UrllibModelCatalog(settings=None)._fetch_sync("https://gw.example/v1", None)  # type: ignore[arg-type]

    assert [m.id for m in models] == [e["id"] for e in _MODELS["data"]]


def test_urllib_catalog_keeps_the_last_hidden_set_when_model_info_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    # A timeout/5xx/bad JSON from `/model/info` must not let embedding ids back into a list
    # that `CachingModelCatalog` then keeps for its whole TTL.
    info = {"data": [{"model_name": "qwen3-embedding-4b", "model_info": {"mode": "embedding"}}]}
    catalog = UrllibModelCatalog(settings=None)  # type: ignore[arg-type]
    monkeypatch.setattr(model_catalog.urllib.request, "urlopen", _fake_urlopen({"/v1/models": _MODELS, "/v1/model/info": info}))
    catalog._fetch_sync("https://gw.example/v1", "key")

    def flaky(request, timeout=None):  # noqa: ARG001
        if request.full_url.endswith("/model/info"):
            raise TimeoutError("timed out")
        return io.BytesIO(json.dumps(_MODELS).encode())

    monkeypatch.setattr(model_catalog.urllib.request, "urlopen", flaky)

    models = catalog._fetch_sync("https://gw.example/v1", "key")

    assert "qwen3-embedding-4b" not in [m.id for m in models] and "glm-5.3" in [m.id for m in models]
