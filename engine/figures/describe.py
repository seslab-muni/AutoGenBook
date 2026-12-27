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
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Callable
from urllib.parse import urlsplit

import openai

from engine.agents.models import FigureDescription
from engine.figures.mine import MANIFEST, SourceFigures
from engine.figures.tables import TableOutcome, TableRebuilder
from engine.figures.types import FigureRecord
from engine.llm.client import LLMClient
from engine.prompts import render
from engine.util.fs import atomic_write_json

if TYPE_CHECKING:
    from engine.config import LLMSettings

PROMPT_ID = "figures/describe"
DESCRIBE_VERSION = "describe-v1"  # bump when the prompt or the output changes meaning
_MAX_SIDE = 1024  # what the model sees; enough to read labels, cheap in tokens
_FAILURES_BEFORE_GIVING_UP = 3


@dataclass
class DescribeOutcome:
    tables: "TableOutcome | None" = None  # table pictures rebuilt as tables, or why not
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


def _vision_key(settings: "LLMSettings") -> tuple[str | None, str]:
    """(key for the vision endpoint, why describing is off or ""). The chat
    key is only ever sent to the chat endpoint's host: a vision endpoint on
    another host needs its own key."""
    if not settings.vision_model:
        return None, "no vision model is configured"
    if settings.vision_api_key:
        return settings.vision_api_key, ""
    if settings.vision_base_url and urlsplit(settings.vision_base_url).netloc.lower() != urlsplit(settings.base_url).netloc.lower():
        return None, "AUTOGENBOOK_VISION_BASE_URL is on another host than the LLM endpoint but AUTOGENBOOK_VISION_API_KEY is not set"
    return settings.api_key, ""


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
        request_timeout_s: float | None = None, budget_s: float | None = None,
    ) -> None:
        """`request_timeout_s` bounds one description (retries and throttling
        waits included), `budget_s` all of them: past it describing stops.
        A run sets both, so a slow or throttled vision endpoint cannot stall
        the book; the API's upload job leaves them open."""
        self.llm = llm
        self.cache_dir = cache_dir
        self.concurrency = max(1, concurrency)
        self.warn = warn
        self.request_timeout_s = request_timeout_s
        self._deadline = time.monotonic() + budget_s if budget_s is not None else None
        self._any_success = False
        self._api_key, self._disabled = _vision_key(llm.settings)

    @property
    def available(self) -> bool:
        return not self._disabled

    @property
    def disabled_reason(self) -> str:
        """Why describing is off ("" while it is on)."""
        return self._disabled

    @property
    def api_key(self) -> str | None:
        return self._api_key

    def within_budget(self) -> bool:
        """Still describing: available and the time budget not used up."""
        if not self.available:
            return False
        if self._deadline is not None and time.monotonic() >= self._deadline:
            self._disabled = "the time budget for figure descriptions is used up"
            return False
        return True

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
            base_url=settings.vision_base_url, api_key=self._api_key,
        )

    async def describe(
        self, figures: SourceFigures, *, force: bool = False, persist: bool = True, uncaptioned_only: bool = False,
    ) -> DescribeOutcome:
        """Describe every kept figure of `figures` that has no description yet
        (all of them with `force`), set aside the ones judged decorative,
        rebuild the table pictures as tables (`engine.figures.tables`) and (`persist`)
        rewrite the manifest, best effort. Never raises for a model, network
        or file-system failure."""
        outcome = DescribeOutcome()
        if not self.available:
            outcome.disabled = self._disabled
            return outcome
        todo = [
            r for r in figures.figures
            if not r.excluded and (force or not r.description) and not (uncaptioned_only and r.caption)
        ]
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
                if not self.within_budget():
                    return
                try:
                    description = await asyncio.wait_for(self._ask(record, figures.directory), self.request_timeout_s)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001 - descriptions are an enhancement
                    outcome.failed += 1
                    failures += 1
                    if _looks_like_no_vision(exc) and not self._any_success:
                        # Only before any picture was accepted: later, a rejection is about that image.
                        self._disabled = f"{self.model} does not accept images ({str(exc)[:160]})"
                    elif failures >= _FAILURES_BEFORE_GIVING_UP:
                        self._disabled = f"{failures} failed requests in a row; last: {str(exc)[:160]}"
                    return
            failures = 0
            self._any_success = True
            self._store(record, description)
            apply(record, description)
            outcome.described += 1

        await asyncio.gather(*(one(r) for r in todo))
        before = [(r.table, r.extra.get("table")) for r in figures.figures]
        outcome.tables = await TableRebuilder(self).rebuild(figures)
        tables_changed = before != [(r.table, r.extra.get("table")) for r in figures.figures]
        if self._disabled:
            outcome.disabled = self._disabled
            message = f"figure descriptions are off: {self._disabled}; figures keep their caption text"
            outcome.warnings.append(message)
            self.warn(message)
        if persist and (outcome.described or outcome.cached or outcome.set_aside or tables_changed):
            try:
                atomic_write_json(figures.directory / MANIFEST, figures.manifest())
            except OSError as exc:
                outcome.warnings.append(f"descriptions not saved next to the figures ({exc})")
        return outcome
