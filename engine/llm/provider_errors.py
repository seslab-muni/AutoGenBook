"""What an LLM provider's error answer says, in a form that is safe to log.

Two questions every caller of the client asks about a failed request:

* `is_unknown_model` - does the answer mean "this model does not exist, or is
  not available to this key"? Nothing helps then but another model: the
  structured-output ladder must not downgrade, a retry cannot succeed, and the
  person who chose the model is the one to tell (issue #431). Gateways word it
  differently: LiteLLM `400 Invalid model name passed in model=...`, OpenAI
  `404 model_not_found`, vLLM `404 The model ... does not exist`, Ollama
  `404 model "..." not found`, OpenRouter `400 ... is not a valid model ID`,
  LiteLLM key rules `401 key not allowed to access model`.
* `describe` - the status, the provider's error type/code/param and its
  message, scrubbed (`scrub`) and cut to a length, for a server log line. A
  provider's text can carry key fragments, bearer tokens or URLs with
  credentials; none of those survive `scrub`.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass

from engine.llm.retry import status_of

__all__ = ["ProviderErrorInfo", "describe", "is_unknown_model", "names_unknown_model", "requested_model", "scrub"]

MAX_MESSAGE_CHARS = 300

# The provider's message names the model as missing or out of reach.
_UNKNOWN_MODEL_RE = re.compile(
    r"invalid model name"
    r"|model_not_found"
    r"|\bno such model\b"
    r"|\bunknown model\b"
    r"|\bnot a valid model\b"
    r"|\bmodel\b[^\n]{0,80}?\b(?:does not exist|not found|is not available|is blocked)"
    r"|not allowed to access (?:this )?model"
    r"|(?:do not|don't|does not) have access to (?:the |this )?model",
    re.IGNORECASE,
)
# Statuses an unknown model is answered with (401/403: a LiteLLM key that may
# not use the model, or a blocked model).
_UNKNOWN_MODEL_STATUS = {400, 401, 403, 404, 422}

_URL_RE = re.compile(r"\b[a-z][a-z0-9+.\-]*://\S+", re.IGNORECASE)
_AUTH_RE = re.compile(r"\b(Bearer|Basic|Token)\s+[A-Za-z0-9._~+/=\-]{6,}", re.IGNORECASE)
# `api_key=`, `litellm_key: `, `x-api-key%3D`, `"master_key": "..."`, `password=`.
_SECRET_PARAM_RE = re.compile(
    r"\b([\w\-]*?(?:key|token|secret|password|authorization)['\"]?\s*(?:=|:|%3D)\s*)(['\"]?)[^\s'\",;&)}]{4,}",
    re.IGNORECASE,
)
# `user:password@host` without a scheme.
_USERINFO_RE = re.compile(r"[^\s:/@'\"]+:[^\s@/'\"]+@(?=[\w\[])")
# Vendor key prefixes (OpenAI/OpenRouter/Anthropic `sk-`, Hugging Face `hf_`,
# Groq `gsk_`, xAI `xai-`, Google `AIza`, GitHub `ghp_`...).
_PREFIXED_KEY_RE = re.compile(r"\b(?:sk|pk|rk|gsk|xai|hf|ghp|gho|ghs)[-_][A-Za-z0-9_\-]{8,}|\bAIza[0-9A-Za-z_\-]{20,}")
# Anything else long and random enough to be a key or its hash: a run of 32+
# letters and digits (hex, base62), or 40+ with base64's `/+=` (an AWS-style
# secret). A model id is split by hyphens and dots into shorter pieces.
_LONG_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9_])(?=[A-Za-z0-9_]*\d)(?=[A-Za-z0-9_]*[A-Za-z])[A-Za-z0-9_]{32,}"
    r"|(?<![A-Za-z0-9/+=])(?=[A-Za-z0-9/+=]*\d)(?=[A-Za-z0-9/+=]*[A-Za-z])[A-Za-z0-9/+=]{40,}"
)


def scrub(text: str, limit: int = MAX_MESSAGE_CHARS) -> str:
    """`text` without keys, bearer tokens, secret parameters and URLs, on one
    line, at most `limit` characters."""
    out = _URL_RE.sub("<url>", text or "")
    out = _USERINFO_RE.sub("<redacted>@", out)
    out = _AUTH_RE.sub(lambda m: f"{m.group(1)} <redacted>", out)
    out = _SECRET_PARAM_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}<redacted>", out)
    out = _PREFIXED_KEY_RE.sub("<redacted>", out)
    out = _LONG_TOKEN_RE.sub("<redacted>", out)
    out = " ".join(out.split())
    return out if len(out) <= limit else out[: limit - 1].rstrip() + "…"


def _body_error(exc: BaseException) -> dict:
    """The provider's `error` object (the SDK keeps it as `exc.body`)."""
    body = getattr(exc, "body", None)
    if isinstance(body, dict):
        inner = body.get("error", body)
        return inner if isinstance(inner, dict) else {}
    return {}


def _message(exc: BaseException) -> str:
    message = _body_error(exc).get("message")
    if isinstance(message, str) and message:
        return message
    return str(getattr(exc, "message", None) or exc)


# A message about a request parameter (a `response_format` the model does not
# take) is never about the model's existence, whatever else it says.
_PARAMETER_RE = re.compile(
    r"response_format|json_schema|json schema|json_object|structured output|guided_|\bparam(?:eter)?s?\b",
    re.IGNORECASE,
)


def names_unknown_model(text: str) -> bool:
    """`text` (a provider message, or a run's recorded error) says the model
    does not exist or is not available to the key."""
    text = text or ""
    return bool(_UNKNOWN_MODEL_RE.search(text)) and not _PARAMETER_RE.search(text)


def is_unknown_model(exc: BaseException) -> bool:
    """The provider answered that the requested model does not exist or is not
    available to this key."""
    if status_of(exc) not in _UNKNOWN_MODEL_STATUS:
        return False
    if str(_body_error(exc).get("code") or "").lower() == "model_not_found":
        return True
    return names_unknown_model(_message(exc))


def requested_model(exc: BaseException) -> str | None:
    """The `model` of the request that failed, read from the request itself."""
    try:
        request = getattr(exc, "request", None)
        payload = json.loads(request.content) if request is not None else None
    except (AttributeError, TypeError, ValueError, RuntimeError):
        return None
    model = payload.get("model") if isinstance(payload, dict) else None
    return model if isinstance(model, str) and model else None


@dataclass(frozen=True)
class ProviderErrorInfo:
    """A provider failure as it may be logged: nothing in it is secret."""

    status: int | None
    type: str | None
    code: str | None
    param: str | None
    message: str

    def __str__(self) -> str:
        parts = [f"status={self.status if self.status is not None else '-'}"]
        for name in ("type", "code", "param"):
            value = getattr(self, name)
            if value:
                parts.append(f"{name}={value}")
        parts.append(f"message={self.message!r}")
        return " ".join(parts)


def _field(error: dict, exc: BaseException, name: str) -> str | None:
    value = error.get(name) if name in error else getattr(exc, name, None)
    return scrub(str(value), 60) if value not in (None, "") else None


def describe(exc: BaseException) -> ProviderErrorInfo:
    """The failure of `exc` (an SDK/httpx error, or anything else) for a log line."""
    error = _body_error(exc)
    return ProviderErrorInfo(
        status=status_of(exc),
        type=_field(error, exc, "type") or (None if error else type(exc).__name__),
        code=_field(error, exc, "code"),
        param=_field(error, exc, "param"),
        message=scrub(_message(exc)),
    )
