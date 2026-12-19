"""Typed agents: `Agent[In, Out]` renders one prompt from the pack with a
typed input and returns a validated pydantic output through the LLM
client's structured-output ladder."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Generic, Mapping, TypeVar

from pydantic import BaseModel

from engine.errors import LanguageMismatch
from engine.llm.client import LLMClient
from engine.prompts import render, render_block
from engine.spec.language import language_mismatch, language_name, normalize_language

LANGUAGE_RETRY_BLOCK = "common/language_retry"

Out = TypeVar("Out", bound=BaseModel)


@dataclass(frozen=True)
class Agent(Generic[Out]):
    """`prompt_id` names the pack file, `output` the schema, `role` the model
    role (`main` or `mini`), `label` the ledger label."""

    prompt_id: str
    output: type[Out]
    label: str
    role: str = "main"
    temperature: float | None = None
    # Output fields holding document text (matched by name at any depth). When set and the
    # prompt renders `language_name`, `run` checks the text is in that language.
    text_fields: tuple[str, ...] = ()

    def messages(self, values: Mapping[str, Any]) -> list[dict[str, str]]:
        return render(self.prompt_id, values)

    async def run(
        self,
        llm: LLMClient,
        values: Mapping[str, Any],
        *,
        node_key: str | None = None,
        model: str | None = None,
        max_tokens: int | None = None,
        reasoning_effort: str | None = None,
    ) -> Out:
        messages = self.messages(values)

        async def call(msgs: list[dict[str, str]], use_model: str | None) -> Out:
            return await llm.structured(
                msgs, self.output, label=self.label, role=self.role, model=use_model,
                node_key=node_key, temperature=self.temperature, max_tokens=max_tokens, reasoning_effort=reasoning_effort,
            )

        out = await call(messages, model)
        language = normalize_language(str(values.get("language_name") or "")) if self.text_fields else None
        if language is None:
            return out
        llm.language_stats["checked"] += 1
        detected = language_mismatch(self.document_text(out), language)
        if detected is None:
            return out
        # Wrong language: once more with the mismatch named, then on the fallback model;
        # still wrong fails this call (a late pass keeps its text, a draft fails its section).
        llm.language_stats["mismatches"] += 1
        expected_name, detected_name = str(values["language_name"]), language_name(detected)
        llm.sink.emit("generate", f"{self.label}: the model answered in {detected_name} instead of {expected_name}; asking again", level="warning", node_key=node_key)
        retry = render_block(LANGUAGE_RETRY_BLOCK, {"language_name": expected_name, "detected_name": detected_name})
        retry_messages = [*messages[:-1], {**messages[-1], "content": f"{messages[-1]['content']}\n\n{retry}"}]
        used = model or llm.settings.resolve(self.role)
        fallback = llm.settings.fallback_model
        attempts: list[tuple[str | None, str]] = [(model, "fixed_by_retry")]
        if fallback and fallback != used:
            attempts.append((fallback, "fixed_by_fallback"))
        for attempt_model, outcome in attempts:
            out = await call(retry_messages, attempt_model)
            detected = language_mismatch(self.document_text(out), language)
            if detected is None:
                llm.language_stats[outcome] += 1
                if outcome == "fixed_by_fallback":
                    llm.sink.emit("generate", f"{self.label}: written by the fallback model {fallback} in {expected_name}", level="warning", node_key=node_key)
                return out
        llm.language_stats["failed"] += 1
        tried = used + (f" and the fallback model {fallback}" if len(attempts) > 1 else "")
        raise LanguageMismatch(f"{self.label}: {tried} kept answering in {language_name(detected)} instead of {expected_name}")

    def document_text(self, out: BaseModel) -> str:
        """The output's document text: every string under a `text_fields` key, at any depth."""
        wanted = set(self.text_fields)
        parts: list[str] = []

        def walk(value: Any, take: bool) -> None:
            if isinstance(value, str):
                if take:
                    parts.append(value)
            elif isinstance(value, dict):
                for key, item in value.items():
                    walk(item, take or key in wanted)
            elif isinstance(value, list):
                for item in value:
                    walk(item, take)

        walk(out.model_dump(), False)
        return "\n".join(parts)
