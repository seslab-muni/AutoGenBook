"""A model the endpoint does not offer (issue #431): recognised in every
gateway's wording, never retried or downgraded, typed for `revise`/`proofread`,
and described for a server log without any secret in it."""

from __future__ import annotations

from pathlib import Path

import httpx
import openai
import pytest
from pydantic import BaseModel

from engine import revise
from engine.config import LLMSettings
from engine.errors import ReviseAuthError, ReviseModelUnavailable, ReviseProviderError
from engine.events import MemorySink
from engine.llm.client import LLMClient
from engine.llm.provider_errors import describe, is_unknown_model, requested_model, scrub
from engine.llm.structured import Level
from engine.llm.usage import UsageLedger
from engine.revision import ReviseRequest, SectionBrief
from fake_llm import Fault, FakeLLM, unknown_model_body

GONE = "qwen3.8-27b"


class Answer(BaseModel):
    title: str


def _status_error(status: int, body: dict, model: str = GONE) -> openai.APIStatusError:
    request = httpx.Request("POST", "http://fake.local/v1/chat/completions", json={"model": model, "messages": []})
    response = httpx.Response(status, json=body, request=request)
    client = openai.OpenAI(api_key="k", base_url="http://fake.local/v1")
    return client._make_status_error_from_response(response)


@pytest.mark.parametrize(
    ("status", "body"),
    [
        (400, unknown_model_body(GONE)),  # e-INFRA LiteLLM, recorded
        (404, {"error": {"message": f"The model `{GONE}` does not exist or you do not have access to it.", "type": "invalid_request_error", "code": "model_not_found"}}),
        (404, {"error": {"message": f"The model `{GONE}` does not exist.", "type": "NotFoundError"}}),  # vLLM
        (404, {"error": {"message": f'model "{GONE}" not found, try pulling it first'}}),  # Ollama
        (400, {"error": {"message": f"{GONE} is not a valid model ID", "code": 400}}),  # OpenRouter
        (401, {"error": {"message": f"key not allowed to access model. This key can only access models=['a']. Tried to access {GONE}"}}),
        (403, {"error": {"message": "litellm.PermissionDeniedError: Model is blocked", "code": "403"}}),
    ],
)
def test_every_gateways_unknown_model_answer_is_recognised(status: int, body: dict) -> None:
    exc = _status_error(status, body)
    assert is_unknown_model(exc)
    assert requested_model(exc) == GONE


@pytest.mark.parametrize(
    ("status", "message"),
    [
        (400, "This model's maximum context length is 8192 tokens."),
        (400, "response_format json_schema is not supported by this model"),
        (401, "Incorrect API key provided"),
        (429, "Model not found in rate-limit table"),  # a rate limit is never "unknown model"
        (503, "The model is not available right now"),  # a busy model is retried, not given up
        # Format rejections that also say "model ... not available / not found" (review of #435).
        (400, "The model qwen does not support structured outputs: response_format json_schema is not available"),
        (400, "Model X: response_format json_schema not found in supported params"),
        (400, "This model is not available for json_object response format"),
        (400, "Unknown model parameter: response_format"),
        (400, "litellm.BadRequestError: model parameter guided_json not found"),
    ],
)
def test_other_failures_are_not_an_unknown_model(status: int, message: str) -> None:
    assert not is_unknown_model(_status_error(status, {"error": {"message": message}}))


def test_scrub_removes_keys_tokens_and_urls_and_limits_the_length() -> None:
    text = (
        "Authentication Error, Invalid proxy server token passed. Received API Key = sk-Zq81abcdEFGH1234ijklMNOP, "
        "Key Hash (Token) =88dc28d0f030c55ed4ab77ed8faf098196cb1c05df778539800c9f1243fe6b4b. "
        "Authorization: Bearer abc.def-ghi123456 at https://user:pw@llm.example.org/v1?api_key=hunter2 "
        "api_key=s3cr3tvalue model=qwen3.8-flash-next"
    )
    out = scrub(text)
    for secret in ("sk-Zq81", "88dc28d0", "abc.def-ghi", "user:pw", "llm.example.org", "hunter2", "s3cr3tvalue"):
        assert secret not in out
    assert "model=qwen3.8-flash-next" in out  # a model id is kept
    for model in ("Qwen/Qwen3-235B-A22B-Instruct-2507-FP8", "nvidia/Llama-3_1-Nemotron-Ultra-253B-v1",
                  "deepseek-r1-distill-qwen-32b-awq-int4", "deepseek-v4.1-flash-thinking"):
        assert model in scrub(f"Invalid model name passed in model={model}.")
    for leaked in ("user:hunter2@10.0.0.1:4000", "litellm_key: abcd1234efgh5678", "master_key=abcd1234efgh",
                   '"x_api_key": "qwerty12345"', "x-api-key%3Dabcd1234efgh", "secret wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY99"):
        out = scrub(leaked)
        assert not any(part in out for part in ("hunter2", "abcd1234", "qwerty123", "wJalrXUtnFEMI")), out
    assert len(scrub("x " * 1000, 50)) <= 50


def test_describe_gives_type_code_param_and_a_scrubbed_message() -> None:
    body = unknown_model_body(GONE)
    body["error"]["message"] += " key=sk-live-1234567890abcdef"
    info = describe(_status_error(400, body))
    assert (info.status, info.type, info.code, info.param) == (400, "invalid_request_error", "400", "model")
    assert "Invalid model name passed in model=qwen3.8-27b" in info.message
    assert "sk-live" not in str(info) and "status=400 type=invalid_request_error" in str(info)
    timeout = describe(httpx.ReadTimeout("timed out"))
    assert timeout.status is None and timeout.type == "ReadTimeout"


def _client(fake: FakeLLM, tmp_path: Path, model: str = GONE) -> LLMClient:
    settings = LLMSettings(base_url="http://fake.local/v1", api_key="k", model=model, mini_model=model, max_retries=3)
    return LLMClient(settings, ledger=UsageLedger(tmp_path / "u.jsonl"), sink=MemorySink(), concurrency=4, transport=fake.transport())


async def test_an_unknown_model_is_asked_once_not_down_the_ladder(tmp_path: Path) -> None:
    """The incident: one request, not json_schema -> json_object -> prompt-only."""
    fake = FakeLLM(served_models=("fake-model",))
    client = _client(fake, tmp_path)
    with pytest.raises(openai.BadRequestError):
        await client.structured([{"role": "user", "content": "x"}], Answer, label="t")
    assert len(fake.chat_calls()) == 1
    assert client.level_for(GONE) == Level.JSON_SCHEMA
    # A caller of the same model right after shares the failure instead of asking again.
    with pytest.raises(openai.BadRequestError):
        await client.structured([{"role": "user", "content": "y"}], Answer, label="t")
    assert len(fake.chat_calls()) == 1
    await client.aclose()


async def test_a_404_that_does_not_name_a_format_is_not_a_format_rejection(tmp_path: Path) -> None:
    fake = FakeLLM(faults=[Fault(status=404, times=None, message="No endpoints found matching your data policy")])
    client = _client(fake, tmp_path, model="m")
    with pytest.raises(openai.NotFoundError):
        await client.structured([{"role": "user", "content": "x"}], Answer, label="t")
    assert len(fake.chat_calls()) == 1
    await client.aclose()


async def test_a_format_rejection_naming_the_model_still_steps_down_the_ladder(tmp_path: Path) -> None:
    fake = FakeLLM(faults=[Fault(status=400, match=lambda c: c.response_format_type == "json_schema", times=None,
                                 message="The model m does not support structured outputs: response_format json_schema is not available")])
    client = _client(fake, tmp_path, model="m")
    assert (await client.structured([{"role": "user", "content": "x"}], Answer, label="t")).title
    assert client.level_for("m") == Level.JSON_OBJECT
    await client.aclose()


def _request(model: str) -> ReviseRequest:
    return ReviseRequest(
        body_markdown="Some text to revise.\n", instruction="Shorter.", brief=SectionBrief(title="T"),
        llm=LLMSettings(base_url="http://fake.local/v1", api_key="k", model=model, mini_model=model, pricing_disabled=True),
    )


async def test_revise_names_the_model_the_endpoint_does_not_offer() -> None:
    fake = FakeLLM(served_models=("fake-model",))
    with pytest.raises(ReviseModelUnavailable) as info:
        await revise(_request(GONE), MemorySink(), transport=fake.transport())
    assert info.value.model == GONE and GONE in str(info.value)
    assert isinstance(info.value.__cause__, openai.BadRequestError)
    assert len(fake.chat_calls()) == 1
    assert info.value.usage["requests"] == 1


async def test_revise_keeps_other_failures_as_they_were() -> None:
    with pytest.raises(ReviseAuthError):
        await revise(_request("fake-model"), MemorySink(), transport=FakeLLM(faults=[Fault(status=401, times=None, message="bad key")]).transport())
    with pytest.raises(ReviseProviderError):
        await revise(_request("fake-model"), MemorySink(),
                     transport=FakeLLM(faults=[Fault(status=400, times=None, message="Invalid request: messages too long")]).transport())


async def test_proofread_names_the_model_too() -> None:
    from engine.proofread import ProofreadRequest, proofread

    request = ProofreadRequest(
        body_markdown="Some text with a eror.\n",
        llm=LLMSettings(base_url="http://fake.local/v1", api_key="k", model=GONE, mini_model=GONE, pricing_disabled=True),
    )
    with pytest.raises(ReviseModelUnavailable) as info:
        await proofread(request, MemorySink(), transport=FakeLLM(served_models=("fake-model",)).transport())
    assert info.value.model == GONE
