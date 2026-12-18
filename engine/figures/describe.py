"""Figure descriptions and kinds from a vision model (the `vision` LLM role).

Optional by design: with no `AUTOGENBOOK_VISION_MODEL`, or a model that turns
images down, figures keep only their caption text and nothing fails. A
description is what lets the writer place a figure that has no caption; the
kind lets decorative pictures (logos, covers, author portraits) be set aside.

Results are cached by image hash and model under the extraction cache, so a
figure is described once however many projects or runs use its source.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import openai

from engine.agents.models import FigureDescription
from engine.figures.mine import MANIFEST, SourceFigures
from engine.figures.types import FigureRecord
from engine.llm.client import LLMClient
from engine.prompts import render
from engine.util.fs import atomic_write_json

PROMPT_ID = "figures/describe"
DESCRIBE_VERSION = "describe-v1"  # bump when the prompt or the output changes meaning
_MAX_SIDE = 1024  # what the model sees; enough to read labels, cheap in tokens
_FAILURES_BEFORE_GIVING_UP = 3


@dataclass
class DescribeOutcome:
    described: int = 0
    cached: int = 0
    failed: int = 0
    set_aside: int = 0  # judged decorative or not useful
    disabled: str = ""  # why describing stopped early ("" = it did not)
    warnings: list[str] = field(default_factory=list)


def image_data_url(path: Path, max_side: int = _MAX_SIDE) -> str:
    from PIL import Image

    with Image.open(path) as image:
        picture = image.convert("RGB")
    picture.thumbnail((max_side, max_side))
    buffer = io.BytesIO()
    picture.save(buffer, format="JPEG", quality=82)
    return "data:image/jpeg;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")


def _looks_like_no_vision(exc: BaseException) -> bool:
    """The endpoint rejected the image itself: the model has no vision input."""
    if not isinstance(exc, (openai.BadRequestError, openai.UnprocessableEntityError, openai.NotFoundError)):
        return False
    message = str(exc).lower()
    return any(word in message for word in ("image", "vision", "multimodal", "multi-modal", "content type", "image_url"))


class FigureDescriber:
    def __init__(
        self, llm: LLMClient, *, cache_dir: Path | None = None, concurrency: int = 2,
        warn: Callable[[str], None] = lambda _m: None,
    ) -> None:
        self.llm = llm
        self.cache_dir = cache_dir
        self.concurrency = max(1, concurrency)
        self.warn = warn
        self._disabled = "" if llm.settings.vision_model else "no vision model is configured"

    @property
    def available(self) -> bool:
        return not self._disabled

    @property
    def model(self) -> str:
        return self.llm.settings.vision_model or ""

    def _cache_path(self, record: FigureRecord) -> Path | None:
        if self.cache_dir is None:
            return None
        key = hashlib.sha256(f"{DESCRIBE_VERSION}:{self.model}:{record.sha256}".encode()).hexdigest()[:40]
        return self.cache_dir / f"figdesc_{key}.json"

    def _cached(self, record: FigureRecord) -> FigureDescription | None:
        path = self._cache_path(record)
        if path is None or not path.is_file():
            return None
        try:
            return FigureDescription.model_validate(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            return None

    def _store(self, record: FigureRecord, description: FigureDescription) -> None:
        path = self._cache_path(record)
        if path is None:
            return
        try:
            atomic_write_json(path, description.model_dump())
        except OSError:
            pass  # a cache may only make describing cheaper, never fail it

    async def _ask(self, record: FigureRecord, directory: Path) -> FigureDescription:
        messages = render(PROMPT_ID, {
            "file_name": Path(record.rel_path).name, "locator": record.loc or "the whole file",
            "caption": " ".join(p for p in (record.label, record.caption) if p) or "(none)",
            "context": record.context or "(none)",
        })
        url = image_data_url(directory / record.asset)
        for message in messages:
            if message["role"] == "user":
                message["content"] = [  # type: ignore[assignment]
                    {"type": "text", "text": message["content"]},
                    {"type": "image_url", "image_url": {"url": url}},
                ]
        settings = self.llm.settings
        return await self.llm.structured(
            messages, FigureDescription, label="figures.describe", role="vision", temperature=0.1,
            base_url=settings.vision_base_url, api_key=settings.vision_api_key,
        )

    async def describe(self, figures: SourceFigures, *, force: bool = False) -> DescribeOutcome:
        """Describe every kept figure of `figures` that has no description yet
        (all of them with `force`), set aside the ones judged decorative, and
        rewrite the manifest. Never raises for a model or network failure."""
        outcome = DescribeOutcome()
        if not self.available:
            outcome.disabled = self._disabled
            return outcome
        todo = [r for r in figures.figures if not r.excluded and (force or not r.description)]
        gate = asyncio.Semaphore(self.concurrency)
        failures = 0

        def apply(record: FigureRecord, description: FigureDescription) -> None:
            record.description = description.description.strip()
            record.kind = description.kind
            if description.kind == "decorative" or not description.useful:
                record.excluded, record.exclude_reason = True, "decorative"
                outcome.set_aside += 1

        async def one(record: FigureRecord) -> None:
            nonlocal failures
            cached = self._cached(record)
            if cached is not None:
                apply(record, cached)
                outcome.cached += 1
                return
            async with gate:
                if not self.available:
                    return
                try:
                    description = await self._ask(record, figures.directory)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001 - descriptions are an enhancement
                    outcome.failed += 1
                    failures += 1
                    if _looks_like_no_vision(exc):
                        self._disabled = f"{self.model} does not accept images ({str(exc)[:160]})"
                    elif failures >= _FAILURES_BEFORE_GIVING_UP:
                        self._disabled = f"{failures} failed requests in a row; last: {str(exc)[:160]}"
                    return
            failures = 0
            self._store(record, description)
            apply(record, description)
            outcome.described += 1

        await asyncio.gather(*(one(r) for r in todo))
        if self._disabled:
            outcome.disabled = self._disabled
            message = f"figure descriptions are off: {self._disabled}; figures keep their caption text"
            outcome.warnings.append(message)
            self.warn(message)
        if outcome.described or outcome.cached or outcome.set_aside:
            atomic_write_json(figures.directory / MANIFEST, figures.manifest())
        return outcome
