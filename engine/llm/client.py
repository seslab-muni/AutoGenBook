"""Async LLM client: one `httpx.AsyncClient` + `openai.AsyncOpenAI` per run.

- Structured output ladder, probed once per model per run: `json_schema`
  (generated from the pydantic model) -> `json_object` -> prompt-only JSON.
  A provider that rejects a level (HTTP 400/422 on the first call, or a
  format-related message later) is downgraded and the request re-sent; the
  chosen level is cached so later calls pay nothing. A reply that does not
  validate gets exactly one repair call.
- Retries on transient errors only, with jittered exponential backoff that
  honours `Retry-After` (or the reset time of a LiteLLM-style 429 body): every
  transient error (timeouts, connection errors, 408/409/425/429/5xx) a
  bounded number of times, a throttled or unavailable endpoint (429/502/503)
  beyond that for a wall-clock budget (`engine/llm/retry.py`).
- Adaptive concurrency (`AdaptiveLimiter`): 429/503 halve the in-flight limit,
  and a level the endpoint keeps refusing becomes the ceiling.
- Streaming (`complete_text(stream=True, on_delta=...)`).
- Every HTTP request, successful or not, is one ledger line.

All outbound HTTP of a run (chat, embeddings, rerank, TTS, pricing, web
checks) goes through `self.http`, whose transport can be injected
(`engine.run(..., transport=...)`); that is how tests use the fake LLM.
"""

from __future__ import annotations

import asyncio
import copy
import re
import time
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, TypeVar

import httpx
import openai
from pydantic import BaseModel, ValidationError

from engine.config import MODEL_DEFAULT_EFFORT, LLMSettings, is_openrouter
from engine.errors import EngineError, OutputLimitError, SchemaError, WhitespaceRunError
from engine.events import EventSink
from engine.llm.limiter import AdaptiveLimiter
from engine.llm.pricing import Pricing
from engine.llm.provider_errors import is_unknown_model, scrub
from engine.llm.retry import (
    THROTTLE_STATUS,
    backoff_seconds,
    gateway_parallel_limit,
    is_transient,
    is_unavailable,
    retry_after_seconds,
    status_of,
)
from engine.llm.structured import Level, extract_json, json_schema_for, looks_unrelated_to_format, names_response_format, schema_instructions
from engine.llm.usage import UsageEntry, UsageLedger

PROBE_FAILURE_TTL_S = 5.0
# How long a model the endpoint did not offer is answered by the main model without asking again.
UNAVAILABLE_TTL_S = 600.0
T = TypeVar("T")
_BARE_JSON_RE = re.compile(r"(?:```(?:json)?\s*)?\{.*\}(?:\s*```)?", re.DOTALL)
M = TypeVar("M", bound=BaseModel)


@dataclass
class ChatResult:
    text: str
    model: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    finish_reason: str | None = None
    level: str | None = None


@dataclass
class _StreamOutcome:
    text: str
    usage: Any
    finish_reason: str | None
    reasoning: str = ""


def _usage_numbers(usage: Any) -> tuple[int, int, int, Any]:
    if usage is None:
        return 0, 0, 0, None
    data = usage.model_dump() if hasattr(usage, "model_dump") else dict(usage)
    prompt = int(data.get("prompt_tokens") or data.get("input_tokens") or 0)
    completion = int(data.get("completion_tokens") or data.get("output_tokens") or 0)
    total = int(data.get("total_tokens") or (prompt + completion))
    return prompt, completion, total, data.get("cost")


def _whitespace_watch(label: str, run: int) -> dict[str, Any]:
    """`_complete_text` arguments that stream a reply and abort it at `run` whitespace characters
    in a row (none when `run` is 0)."""
    if run <= 0:
        return {}
    # Whitespace counts only outside JSON strings: spaces inside a string (a padded table cell) are
    # text, and raw newlines or tabs cannot be in one; the runaway is whitespace between tokens.
    state = {"started": False, "in_string": False, "escaped": False, "run": 0}

    def reset() -> None:  # a new stream (a retry, a re-send) starts from the top
        state.update(started=False, in_string=False, escaped=False, run=0)

    def on_delta(delta: str) -> None:
        for ch in delta:
            if not state["started"]:
                state["started"] = ch in "{["
                continue
            if state["in_string"]:
                if state["escaped"]:
                    state["escaped"] = False
                elif ch == "\\":
                    state["escaped"] = True
                elif ch == '"':
                    state["in_string"] = False
                continue
            if ch == '"':
                state["in_string"], state["run"] = True, 0
            elif ch.isspace():
                state["run"] += 1
                if state["run"] >= run:
                    raise WhitespaceRunError(label, f"the reply ran into {run} whitespace characters in a row outside its strings (a JSON string closed early)")
            else:
                state["run"] = 0

    on_delta.reset = reset  # type: ignore[attr-defined]
    return {"stream": True, "on_delta": on_delta}


def _refuses_cap(message: str) -> bool:
    """A 400 about the requested output length (prompt + max_tokens over the context window)."""
    lowered = message.lower()
    return looks_unrelated_to_format(message) and ("max_tokens" in lowered or "maximum context" in lowered or "context length" in lowered)


# A stream that broke (the guard's transport): asked again without streaming.
_STREAM_ERRORS = (openai.APIConnectionError, openai.APITimeoutError, httpx.TransportError, httpx.TimeoutException)
# The structured-output guard's outcomes, reported in run_meta.json `stats.llm_guard`.
GUARD_STATS = {"guarded": 0, "whitespace": 0, "capped": 0, "fell_back": 0, "failed": 0, "stream_errors": 0}


# Language guard outcomes (engine/agents/base.py): `kept` counts mismatches only warned
# about (agents that do not enforce the language).
LANGUAGE_STATS = {"checked": 0, "mismatches": 0, "fixed_by_retry": 0, "fixed_by_fallback": 0, "failed": 0, "kept": 0}


class LLMClient:
    def __init__(
        self,
        settings: LLMSettings,
        *,
        ledger: UsageLedger,
        sink: EventSink,
        concurrency: int,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.settings = settings
        self.ledger = ledger
        self.sink = sink
        timeout = httpx.Timeout(settings.timeout_s, connect=min(30.0, settings.timeout_s))
        self.http = httpx.AsyncClient(transport=transport, timeout=timeout, follow_redirects=True)
        self.limiter = AdaptiveLimiter(concurrency, on_change=self._on_limit_change)
        self._clock: Callable[[], float] = time.monotonic  # the retry budget's clock (tests replace it)
        self.pricing = Pricing(
            base_url=settings.base_url,
            enabled=settings.is_openrouter and not settings.pricing_disabled,
            http=self.http,
            api_key=settings.api_key,
            cache_path=settings.pricing_cache_path,
            timeout_s=settings.pricing_timeout_s,
        )
        self._clients: dict[tuple[str, str], openai.AsyncOpenAI] = {}
        self._levels: dict[str, Level] = {}
        self._settled: set[str] = set()
        self._probe_locks: dict[str, asyncio.Lock] = {}
        # model -> (when, error) of a probe that failed for a reason unrelated to the response format
        self._probe_failures: dict[str, tuple[float, BaseException]] = {}
        self._no_temperature: set[str] = set()
        self._no_stream_options: set[str] = set()
        # (model, effort) pairs the endpoint rejected: roles send different efforts to one model
        # (the reviewer's own, issue #249), and one rejected value must not drop the others.
        self._no_reasoning_effort: set[tuple[str, str]] = set()
        # Text models of the chat endpoint the endpoint did not offer -> when that was found
        # (issue #433); shared by every fork, each of which answers them with its own main model.
        self._unavailable: dict[str, float] = {}
        # Language guard outcomes (engine/agents/base.py), reported in run_meta.json `stats.language`.
        self.language_stats: dict[str, int] = dict(LANGUAGE_STATS)
        # The structured-output guard's outcomes (`_guarded`), reported in run_meta.json `stats.llm_guard`.
        self.guard_stats: dict[str, int] = dict(GUARD_STATS)

    _shared = False

    def fork(self, ledger: UsageLedger, sink: EventSink, settings: LLMSettings | None = None) -> "LLMClient":
        """A view of this client with its own usage ledger, event sink and
        (optionally) settings, sharing the HTTP client, limiter and the
        per-model structured-output capabilities, so one probe per model serves
        every caller. `aclose()` on the view closes nothing."""
        clone = copy.copy(self)
        clone.ledger, clone.sink, clone._shared = ledger, sink, True
        if settings is not None:
            clone.settings = settings
        return clone

    # ------------------------------------------------------------ plumbing
    def _on_limit_change(self, old: int, new: int, reason: str) -> None:
        if reason == "throttled":
            self.sink.emit("info", f"LLM endpoint is throttling (429/503): concurrency {old} -> {new}", level="warning")
        elif reason == "ceiling":
            self.sink.emit("info", f"LLM endpoint does not sustain {old} parallel requests: concurrency ceiling {old} -> {new}", level="warning")
        elif reason == "probe":
            self.sink.emit("info", f"LLM concurrency ceiling raised for a probe: {old} -> {new}")
        else:
            self.sink.emit("info", f"LLM concurrency recovered: {old} -> {new}")

    def openai_for(self, base_url: str | None = None, api_key: str | None = None) -> openai.AsyncOpenAI:
        base = (base_url or self.settings.base_url).rstrip("/")
        key = api_key or self.settings.api_key
        if not key:
            if is_openrouter(base):
                raise EngineError(
                    "Missing OPENROUTER_API_KEY. Set it (or AUTOGENBOOK_LLM_BASE_URL and "
                    "AUTOGENBOOK_LLM_API_KEY for another OpenAI-compatible endpoint) before running."
                )
            key = "local"
        cache_key = (base, key)
        client = self._clients.get(cache_key)
        if client is None:
            headers: dict[str, str] = {}
            if self.settings.http_referer:
                headers["HTTP-Referer"] = self.settings.http_referer
            if self.settings.x_title:
                headers["X-Title"] = self.settings.x_title
            client = openai.AsyncOpenAI(
                base_url=base,
                api_key=key,
                max_retries=0,
                timeout=self.settings.timeout_s,
                http_client=self.http,
                default_headers=headers or None,
            )
            self._clients[cache_key] = client
        return client

    async def _call(
        self,
        fn: Callable[[], Awaitable[T]],
        *,
        label: str,
        kind: str,
        model: str,
        node_key: str | None = None,
        response_format: str | None = None,
        usage_of: Callable[[T], tuple[int, int, int, Any]] = lambda _r: (0, 0, 0, None),
        limited: bool = True,
        retry_budget_s: float | None = None,
    ) -> T:
        """One logical request with transient retries and a ledger entry per
        attempt. `limited=False` (media such as TTS) bypasses the adaptive
        LLM limiter: those requests do not compete for chat concurrency.

        A transient error is retried `settings.max_retries` times; a
        throttled/unavailable endpoint beyond that for as long as
        `retry_budget_s` (default `settings.retry_budget_s`) since its first
        such reply - a wait that would end past the budget is not started."""
        budget = self.settings.retry_budget_s if retry_budget_s is None else retry_budget_s
        attempt = 0
        failures = 0
        unavailable_since: float | None = None
        while True:
            attempt += 1
            started = time.perf_counter()
            try:
                if limited:
                    async with self.limiter.slot():
                        result = await fn()
                else:
                    result = await fn()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - classified below, re-raised when fatal
                status = status_of(exc)
                self.ledger.record(
                    UsageEntry(
                        label=label, kind=kind, model=model, node_key=node_key, attempt=attempt,
                        status=status if status is not None else type(exc).__name__,
                        response_format=response_format, latency_s=round(time.perf_counter() - started, 3),
                        error=scrub(str(exc), 500),
                    )
                )
                if status in THROTTLE_STATUS and limited:
                    self.limiter.on_throttle(gateway_parallel_limit(exc))
                if not is_transient(exc):
                    raise
                failures += 1
                # The server's hint is a lower bound: a gateway that keeps answering
                # `Retry-After: 0` for the whole budget is not hammered.
                delay = backoff_seconds(failures - 1)
                hint = retry_after_seconds(exc)
                if hint is not None:
                    delay = max(delay, backoff_seconds(0, retry_after=hint))
                what = status or type(exc).__name__
                unavailable = is_unavailable(exc)
                if unavailable and unavailable_since is None:
                    unavailable_since = self._clock()
                if failures <= self.settings.max_retries:
                    note = f"transient error ({what}); retry {failures}/{self.settings.max_retries} in {delay:.1f}s"
                elif unavailable and unavailable_since is not None:
                    left = budget - (self._clock() - unavailable_since)
                    if delay > left:
                        raise
                    note = f"endpoint unavailable ({what}); retry in {delay:.1f}s, {left:.0f}s of the retry budget left"
                else:
                    raise
                self.sink.emit("info", f"{label}: {note}", level="debug", node_key=node_key)
                await asyncio.sleep(delay)
                continue
            prompt, completion, total, provider_cost = usage_of(result)
            if kind == "tts":  # priced per character/second, not per token: provider-reported or unknown
                cost, source = (float(provider_cost), "provider") if provider_cost is not None else (None, None)
            else:
                cost, source = await self.pricing.cost(model, prompt, completion, provider_cost)
            self.ledger.record(
                UsageEntry(
                    label=label, kind=kind, model=model, node_key=node_key, attempt=attempt, status="ok",
                    response_format=response_format, prompt_tokens=prompt, completion_tokens=completion,
                    total_tokens=total, cost_usd=cost, cost_source=source,
                    latency_s=round(time.perf_counter() - started, 3),
                )
            )
            if limited:
                self.limiter.on_success()
            return result

    # ------------------------------------------------------------------ chat
    def in_place_of(self, model: str, base_url: str | None = None) -> str:
        """The model that answers for `model`: the main model when the endpoint did
        not offer `model` (`_replacement`) in the last `UNAVAILABLE_TTL_S`, else `model`."""
        found = self._unavailable.get(model)
        if base_url is not None or found is None or model == self.settings.model:
            return model
        if time.monotonic() - found >= UNAVAILABLE_TTL_S:
            self._unavailable.pop(model, None)
            return model
        return self.settings.model

    def _replacement(self, model: str, exc: BaseException, base_url: str | None, node_key: str | None) -> str | None:
        """The main model, when `exc` says the endpoint does not offer `model`, a text model
        of the chat endpoint other than the main one: the mini model, a copy-editor, the
        language fallback - deployment settings the author cannot change, while the main model
        is the run's (the project's) own. A vision model is never replaced by a text model."""
        main = self.settings.model
        if base_url is not None or model == main or not is_unknown_model(exc):
            return None
        if model in {self.settings.vision_model, self.settings.table_check_model}:
            return None
        if self.in_place_of(model) == model:  # not known yet (concurrent calls fail together)
            self._unavailable[model] = time.monotonic()
            self.sink.emit(
                "info", f'The LLM endpoint does not offer the model "{model}"; using "{main}" in its place',
                level="warning", node_key=node_key, payload={"model": model, "replacement": main},
            )
        return main

    async def complete_text(
        self,
        messages: list[dict[str, Any]],
        *,
        label: str,
        role: str = "main",
        model: str | None = None,
        node_key: str | None = None,
        base_url: str | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        """One chat completion (`_complete_text`). A text model the endpoint does not offer
        is answered by the main model from then on (`_replacement`, issue #433)."""
        chosen = self.in_place_of(model or self.settings.resolve(role), base_url)
        try:
            return await self._complete_text(messages, label=label, model=chosen, node_key=node_key, base_url=base_url, **kwargs)
        except openai.APIStatusError as exc:
            replacement = self._replacement(chosen, exc, base_url, node_key)
            if replacement is None:
                raise
            return await self._complete_text(
                messages, label=label, model=replacement, node_key=node_key, base_url=base_url, **kwargs
            )

    async def _complete_text(
        self,
        messages: list[dict[str, Any]],
        *,
        label: str,
        role: str = "main",
        model: str | None = None,
        node_key: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        response_format: dict[str, Any] | None = None,
        stream: bool = False,
        on_delta: Callable[[str], None] | None = None,
        base_url: str | None = None,
        api_key: str | None = None,
        reasoning_effort: str | None = None,
    ) -> ChatResult:
        """`base_url`/`api_key` send the request to another endpoint than the
        chat one (a dedicated vision endpoint); None means the chat endpoint.
        `reasoning_effort` overrides the settings' value for this call (None:
        the settings' value; `MODEL_DEFAULT_EFFORT`: send none, the model decides)."""
        model = model or self.settings.resolve(role)
        client = self.openai_for(base_url, api_key)
        rf_label = (response_format or {}).get("type") if response_format else None

        while True:
            kwargs: dict[str, Any] = {"model": model, "messages": messages}
            temp = self.settings.temperature if temperature is None else temperature
            if model not in self._no_temperature:
                kwargs["temperature"] = temp
            if max_tokens:
                kwargs["max_tokens"] = max_tokens
            if response_format:
                kwargs["response_format"] = response_format
            # extra_body rather than named arguments: independent of the SDK version.
            extra_body: dict[str, Any] = {}
            if self.settings.is_openrouter:
                extra_body["usage"] = {"include": True}
            effort = None if reasoning_effort == MODEL_DEFAULT_EFFORT else (reasoning_effort or self.settings.reasoning_effort)
            if effort and (model, effort) not in self._no_reasoning_effort:
                extra_body["reasoning_effort"] = effort
            if extra_body:
                kwargs["extra_body"] = extra_body
            try:
                if not stream:
                    completion = await self._call(
                        lambda: client.chat.completions.create(**kwargs),
                        label=label, kind="chat", model=model, node_key=node_key,
                        response_format=rf_label or "text", usage_of=lambda r: _usage_numbers(getattr(r, "usage", None)),
                    )
                    choice = completion.choices[0] if completion.choices else None
                    message = choice.message if choice else None
                    text = (message.content if message else None) or ""
                    finish = choice.finish_reason if choice else None
                    if not text and message is not None and finish == "stop":
                        # Some reasoning parsers (vLLM without think tags) file a finished
                        # answer under reasoning_content. Only a bare JSON answer is taken
                        # from there - never scratch work that merely contains a draft,
                        # and never a reply cut off by the output limit.
                        extra = message.model_dump() if hasattr(message, "model_dump") else {}
                        reasoning = str(extra.get("reasoning_content") or extra.get("reasoning") or "").strip()
                        if _BARE_JSON_RE.fullmatch(reasoning):
                            text = reasoning
                    p, c, t, _ = _usage_numbers(getattr(completion, "usage", None))
                    return ChatResult(text, model, p, c, t, choice.finish_reason if choice else None, rf_label)
                outcome = await self._call(
                    lambda: self._consume_stream(client, kwargs, model, on_delta),
                    label=label, kind="chat_stream", model=model, node_key=node_key,
                    response_format=rf_label or "text", usage_of=lambda r: _usage_numbers(r.usage),
                )
                p, c, t, _ = _usage_numbers(outcome.usage)
                text = outcome.text
                if not text and outcome.finish_reason == "stop" and _BARE_JSON_RE.fullmatch(outcome.reasoning.strip()):
                    text = outcome.reasoning.strip()  # the unstreamed path's reasoning_content rule, above
                return ChatResult(text, model, p, c, t, outcome.finish_reason, rf_label)
            except openai.BadRequestError as exc:
                message = str(exc).lower()
                if "temperature" in message and model not in self._no_temperature:
                    self._no_temperature.add(model)
                    continue
                if (
                    ("reasoning_effort" in message or "reasoning effort" in message)
                    and "reasoning_effort" in (kwargs.get("extra_body") or {})
                ):
                    # The model does not take it (e.g. a non-reasoning mini model): drop this value for this model.
                    self._no_reasoning_effort.add((model, kwargs["extra_body"]["reasoning_effort"]))
                    continue
                if stream and "stream_options" in message and model not in self._no_stream_options:
                    self._no_stream_options.add(model)
                    continue
                raise

    async def _consume_stream(
        self, client: openai.AsyncOpenAI, kwargs: dict[str, Any], model: str, on_delta: Callable[[str], None] | None
    ) -> _StreamOutcome:
        extra: dict[str, Any] = {"stream": True}
        if model not in self._no_stream_options:
            extra["stream_options"] = {"include_usage": True}
        stream = await client.chat.completions.create(**kwargs, **extra)
        reset = getattr(on_delta, "reset", None)
        if reset is not None:
            reset()
        parts: list[str] = []
        thinking: list[str] = []
        usage = None
        finish = None
        try:
            async for chunk in stream:
                if chunk.choices:
                    delta_obj = chunk.choices[0].delta
                    delta = delta_obj.content or ""
                    if delta:
                        parts.append(delta)
                        if on_delta is not None:
                            on_delta(delta)
                    elif not parts:  # a reasoning parser may file a finished answer there (see `chat`)
                        fields = delta_obj.model_dump() if hasattr(delta_obj, "model_dump") else {}
                        thinking.append(str(fields.get("reasoning_content") or fields.get("reasoning") or ""))
                    finish = chunk.choices[0].finish_reason or finish
                if getattr(chunk, "usage", None) is not None:
                    usage = chunk.usage
        except BaseException:
            # The consumer gave up (e.g. `on_delta` saw a runaway) or the stream broke: close the
            # connection, so the endpoint stops generating instead of running on to its limit.
            await stream.close()
            raise
        return _StreamOutcome("".join(parts), usage, finish, "".join(thinking))

    # ------------------------------------------------------------ structured
    def level_for(self, model: str) -> Level:
        return self._levels.get(model, Level.JSON_SCHEMA)

    async def structured(
        self,
        messages: list[dict[str, Any]],
        output: type[M],
        *,
        label: str,
        role: str = "main",
        model: str | None = None,
        node_key: str | None = None,
        base_url: str | None = None,
        **kwargs: Any,
    ) -> M:
        """A reply validated against `output` (`_structured`). A text model the endpoint
        does not offer is answered by the main model from then on (`_replacement`)."""
        chosen = self.in_place_of(model or self.settings.resolve(role), base_url)
        try:
            return await self._guarded(messages, output, label=label, model=chosen, node_key=node_key, base_url=base_url, **kwargs)
        except openai.APIStatusError as exc:
            replacement = self._replacement(chosen, exc, base_url, node_key)
            if replacement is None:
                raise
            return await self._guarded(
                messages, output, label=label, model=replacement, node_key=node_key, base_url=base_url, **kwargs
            )

    async def _guarded(self, messages: list[dict[str, Any]], output: type[M], *, label: str, node_key: str | None = None, **kwargs: Any) -> M:
        """`_structured` behind the structured-output guard (`LLMSettings.guard`, issue #475). A request
        sent with a reasoning effort other than `none` is streamed and stopped at a run of whitespace
        outside its JSON strings, capped at `guard_max_tokens` (or the caller's smaller limit), and a reply
        stopped or cut off is asked once more at `guard_fallback_effort` - never sent to a JSON repair,
        which would run away again. A broken stream is asked again unstreamed; a cap the endpoint refuses
        (prompt + max_tokens over its context) is dropped. Requests that send no effort (unset, or
        `default`: the citation check's stage 2 has its own cap and no-verdict rule) or `none` pass
        through unchanged."""
        settings = self.settings
        effort = kwargs.get("reasoning_effort") or settings.reasoning_effort
        if not settings.guard or effort in (None, "none", MODEL_DEFAULT_EFFORT):
            return await self._structured(messages, output, label=label, node_key=node_key, **kwargs)
        self.guard_stats["guarded"] += 1
        own_cap = kwargs.get("max_tokens")
        cap = min(own_cap or settings.guard_max_tokens, settings.guard_max_tokens)
        guarded = {**kwargs, "max_tokens": cap, "raise_on_length": True, "abort_whitespace_run": settings.guard_whitespace_run}

        async def attempt(args: dict[str, Any]) -> M:
            try:
                try:
                    return await self._structured(messages, output, label=label, node_key=node_key, **args)
                except openai.BadRequestError as exc:
                    if own_cap or args.get("max_tokens") is None or not _refuses_cap(str(exc)):
                        raise
                    self.sink.emit("generate", f"{label}: the endpoint refused the guard's {cap}-token cap; asking without it",
                                   level="warning", node_key=node_key)
                    args = {**args, "max_tokens": None}
                    return await self._structured(messages, output, label=label, node_key=node_key, **args)
            except _STREAM_ERRORS as exc:
                self.guard_stats["stream_errors"] += 1
                self.sink.emit("generate", f"{label}: the streamed reply broke ({type(exc).__name__}); asking again unstreamed",
                               level="warning", node_key=node_key)
                self._probe_failures.pop(str(args.get("model") or ""), None)
                return await self._structured(messages, output, label=label, node_key=node_key, **{**args, "abort_whitespace_run": 0})

        try:
            return await attempt(guarded)
        except OutputLimitError as exc:
            first_error = exc
            kind = "whitespace" if isinstance(exc, WhitespaceRunError) else "capped"
            self.guard_stats[kind] += 1
            what = "ran into a run of whitespace" if kind == "whitespace" else f"reached its {cap}-token limit"
            fallback = settings.guard_fallback_effort
            self.sink.emit("generate", f"{label}: the reply {what} at reasoning effort {effort}; asking once more at {fallback}",
                           level="warning", node_key=node_key)
        # The retry is watched like the first try unless it sends `none` (which has not shown the failure).
        retry = {**guarded, "reasoning_effort": fallback, "abort_whitespace_run": settings.guard_whitespace_run if fallback != "none" else 0}
        try:
            out = await attempt(retry)
        except (OutputLimitError, openai.BadRequestError) as exc:
            # Cut off again, or the endpoint refuses the fallback effort (a model whose reasoning is
            # mandatory): the request fails as a schema failure would.
            self.guard_stats["failed"] += 1
            if isinstance(exc, OutputLimitError):
                raise
            raise first_error from exc
        self.guard_stats["fell_back"] += 1
        return out

    async def _structured(
        self,
        messages: list[dict[str, Any]],
        output: type[M],
        *,
        label: str,
        model: str,
        node_key: str | None = None,
        temperature: float | None = None,
        base_url: str | None = None,
        api_key: str | None = None,
        max_tokens: int | None = None,
        reasoning_effort: str | None = None,
        raise_on_length: bool = False,
        abort_whitespace_run: int = 0,
    ) -> M:
        """A reply validated against `output`. `max_tokens` caps each completion
        (reasoning included); `reasoning_effort` overrides the settings' value.
        `raise_on_length`: a reply cut off at its output limit raises `OutputLimitError` instead of
        being sent back for a repair. `abort_whitespace_run` > 0 streams the reply and aborts it
        (`WhitespaceRunError`) at that many whitespace characters in a row (`_guarded`)."""
        name = output.__name__
        schema = json_schema_for(output)
        lock = self._probe_locks.setdefault(model, asyncio.Lock())
        probing = model not in self._settled
        if probing:
            await lock.acquire()
            probing = model not in self._settled
            if not probing:
                lock.release()
            else:
                failed = self._probe_failures.get(model)
                if failed is not None and time.monotonic() - failed[0] < PROBE_FAILURE_TTL_S:
                    # The call that held the probe just failed for a reason that is not about the
                    # format (dead endpoint, bad key): share its failure instead of queueing a
                    # full timeout per waiter.
                    lock.release()
                    raise failed[1]
        try:
            level = self.level_for(model)
            while True:
                msgs = self._json_messages(messages, name, schema, level)
                try:
                    result = await self._complete_text(
                        msgs, label=label, model=model, node_key=node_key, temperature=temperature,
                        response_format=self._response_format(level, name, schema), base_url=base_url, api_key=api_key,
                        max_tokens=max_tokens, reasoning_effort=reasoning_effort,
                        **_whitespace_watch(label, abort_whitespace_run),
                    )
                    break
                except (openai.BadRequestError, openai.UnprocessableEntityError, openai.NotFoundError) as exc:
                    message = str(exc)
                    explicit = getattr(exc, "param", None) == "response_format" or names_response_format(message)
                    if not explicit and is_unknown_model(exc):
                        # No level helps a model the endpoint does not offer (issue #431):
                        # fail now, and let concurrent callers of this model share it.
                        if probing:
                            self._probe_failures[model] = (time.monotonic(), exc)
                        raise
                    # Settled models downgrade only on an explicit response_format
                    # rejection; while probing, a 400/422 not clearly unrelated counts
                    # (and is recorded only if the weaker level then succeeds). A 404
                    # is about a format only when it says so (OpenRouter's "requested
                    # parameters").
                    vague = probing and not isinstance(exc, openai.NotFoundError) and not looks_unrelated_to_format(message)
                    downgrade = explicit or vague
                    if level < Level.PROMPT and downgrade:
                        new_level = Level(level + 1)
                        self.sink.emit("info", f"Model {model} rejected response_format={level.label}; trying {new_level.label}", level="debug")
                        level = new_level
                        continue
                    # Not a format problem (e.g. context length), or no weaker level
                    # left: this attempt's own error is the one to report; the
                    # recorded level is unchanged.
                    raise
            # A downgrade is recorded only once a call at the weaker level
            # succeeded, and never undone by a concurrent call that started
            # at the stronger level.
            if level > self.level_for(model):
                self._levels[model] = level
                self.sink.emit("info", f"Model {model}: structured output via {level.label}", level="warning")
            if probing:
                self._settled.add(model)
                self._probe_failures.pop(model, None)
        except (openai.AuthenticationError, openai.PermissionDeniedError, openai.APIConnectionError, openai.InternalServerError) as exc:
            if probing:  # endpoint-wide failures only: a call-specific 400 says nothing about the next caller
                self._probe_failures[model] = (time.monotonic(), exc)
            raise
        finally:
            if probing and lock.locked():
                lock.release()

        if raise_on_length and result.finish_reason == "length":
            raise OutputLimitError(label, f"the reply reached its output limit ({max_tokens or 'the endpoint maximum'} tokens, finish_reason=length)")
        if not (result.text or "").strip() and result.finish_reason == "length":
            raise SchemaError(label, "the model returned no content before reaching its output limit (finish_reason=length)")

        try:
            return output.model_validate(extract_json(result.text))
        except (ValueError, ValidationError) as first_error:
            detail = _short_error(first_error)
        repair = self._json_messages(messages, name, schema, level) + [
            {"role": "assistant", "content": (result.text or "")[:30000]},
            {
                "role": "user",
                "content": (
                    f"That reply cannot be used: {detail}. Reply again with only the corrected JSON "
                    f"object for schema {name}, keeping all content that was valid."
                ),
            },
        ]
        fixed = await self._complete_text(
            repair, label=f"{label}.repair", model=model, node_key=node_key, temperature=temperature,
            response_format=self._response_format(level, name, schema), base_url=base_url, api_key=api_key,
            max_tokens=max_tokens, reasoning_effort=reasoning_effort,
            **_whitespace_watch(f"{label}.repair", abort_whitespace_run),
        )
        if raise_on_length and fixed.finish_reason == "length":
            raise OutputLimitError(label, f"the repaired reply reached its output limit ({max_tokens} tokens, finish_reason=length)")
        try:
            return output.model_validate(extract_json(fixed.text))
        except (ValueError, ValidationError) as second_error:
            raise SchemaError(label, _short_error(second_error)) from second_error

    @staticmethod
    def _response_format(level: Level, name: str, schema: dict[str, Any]) -> dict[str, Any] | None:
        if level == Level.JSON_SCHEMA:
            return {"type": "json_schema", "json_schema": {"name": name, "schema": schema, "strict": True}}
        if level == Level.JSON_OBJECT:
            return {"type": "json_object"}
        return None

    @staticmethod
    def _json_messages(messages: list[dict[str, Any]], name: str, schema: dict[str, Any], level: Level) -> list[dict[str, Any]]:
        if level == Level.JSON_SCHEMA:
            note = f"Respond with a JSON object (schema {name})."
        else:
            note = schema_instructions(name, schema)
        out = [dict(m) for m in messages]
        for message in out:
            if message.get("role") == "system":
                message["content"] = f"{message.get('content', '')}\n\n{note}".strip()
                return out
        return [{"role": "system", "content": note}] + out

    # ------------------------------------------------------- other endpoints
    async def embed(
        self,
        texts: list[str],
        *,
        model: str,
        base_url: str | None = None,
        api_key: str | None = None,
        label: str = "embed",
        batch_size: int = 64,
        limited: bool = True,
        parallel: int = 1,
        gate: asyncio.Semaphore | None = None,
    ) -> list[list[float]]:
        """`limited=False` keeps the requests off the chat limiter (a dedicated
        embedding key); `parallel > 1` keeps that many batches in flight. The
        vectors always come back in the order of `texts`."""
        client = self.openai_for(base_url, api_key)
        batches = [texts[start : start + batch_size] for start in range(0, len(texts), batch_size)]

        async def one(batch: list[str]) -> list[list[float]]:
            resp = await self._call(
                lambda: client.embeddings.create(model=model, input=batch),
                label=label, kind="embeddings", model=model, limited=limited,
                usage_of=lambda r: _usage_numbers(getattr(r, "usage", None)),
            )
            ordered = sorted(resp.data, key=lambda d: d.index)
            return [list(map(float, d.embedding)) for d in ordered]

        vectors: list[list[float]] = []
        if gate is not None or (parallel > 1 and len(batches) > 1):
            # A shared gate bounds requests across concurrent embed() calls, single-batch calls included.
            gate = gate or asyncio.Semaphore(parallel)
            results: list[list[list[float]]] = [[] for _ in batches]

            failed = False
            first_error: BaseException | None = None

            async def gated(index: int, batch: list[str]) -> None:
                nonlocal failed, first_error
                async with gate:
                    if failed:  # a sibling failed while this one waited for the gate: never start it
                        return
                    try:
                        results[index] = await one(batch)
                    except asyncio.CancelledError:
                        raise
                    except BaseException as exc:
                        failed = True
                        first_error = first_error or exc
                        raise

            # TaskGroup: the first failure (or a cancel of the caller) cancels every other batch.
            try:
                async with asyncio.TaskGroup() as group:
                    for index, batch in enumerate(batches):
                        group.create_task(gated(index, batch))
            except BaseExceptionGroup:
                if first_error is not None:
                    raise first_error from None  # the real cause, not "unhandled errors in a TaskGroup"
                raise
            for part in results:
                vectors.extend(part)
        else:
            for batch in batches:
                vectors.extend(await one(batch))
        return vectors

    async def post_json(
        self, url: str, payload: dict[str, Any], *, label: str, kind: str, model: str, api_key: str | None = None,
        limited: bool = True, retry_budget_s: float | None = None,
    ) -> Any:
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}

        async def fn() -> Any:
            resp = await self.http.post(url, json=payload, headers=headers)
            resp.raise_for_status()
            return resp.json()

        def usage_of(data: Any) -> tuple[int, int, int, Any]:
            usage = (data or {}).get("usage") if isinstance(data, dict) else None
            return _usage_numbers(usage) if isinstance(usage, dict) else (0, 0, 0, None)

        return await self._call(fn, label=label, kind=kind, model=model, usage_of=usage_of, limited=limited,
                                retry_budget_s=retry_budget_s)

    async def post_bytes(
        self, url: str, payload: dict[str, Any], *, label: str, kind: str, model: str, api_key: str | None = None,
        node_key: str | None = None, limited: bool = True, timeout: float | None = None,
    ) -> bytes:
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        cost: dict[str, float | None] = {"value": None}

        async def fn() -> bytes:
            resp = await self.http.post(url, json=payload, headers=headers, **({"timeout": timeout} if timeout else {}))
            resp.raise_for_status()
            reported = resp.headers.get("x-openrouter-cost") or resp.headers.get("x-cost-usd")
            try:
                cost["value"] = float(reported) if reported else None
            except ValueError:
                cost["value"] = None
            return resp.content

        return await self._call(fn, label=label, kind=kind, model=model, node_key=node_key, limited=limited,
                                usage_of=lambda _data: (0, 0, 0, cost["value"]))

    async def aclose(self) -> None:
        if self._shared:
            return
        for client in self._clients.values():
            try:
                await client.close()
            except Exception:  # noqa: BLE001
                pass
        await self.http.aclose()


def _short_error(exc: BaseException) -> str:
    text = str(exc).replace("\n", " ")
    return text[:400]
