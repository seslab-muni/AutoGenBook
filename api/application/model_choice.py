"""Which model a run built on an earlier one uses (issue #433).

A section regenerate, a citation check, an export and a retry continue the book
of their base run, so they keep its model while the LLM endpoint still offers
it: one book, one model's voice. The endpoint retires model names without
notice; once it no longer offers the base run's model, the run takes the
project's current model, else the deployment's default. Which model ran is the
run's own `options.llm_model`, and a switch is named in the run's events.

"No longer offered" is what the endpoint's model list says
(`GET /system/models`, cached ~5 minutes), or - for a model the list still
shows but the endpoint refuses (a blocked model, a stale list) - the latest
run on the same work directory that used the model failed because the
endpoint did not offer it. When the list cannot be read, only that history
counts.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone

from api.domain.models import Run, RunKind, RunStatus
from api.domain.ports import ModelCatalog
from api.application.run_errors import model_refused

__all__ = [
    "ModelChoice",
    "choose_model",
    "model_unavailable_message",
    "offered_models",
    "refused_models",
    "switch_message",
]

logger = logging.getLogger("api.application.model_choice")

_EPOCH = datetime.min.replace(tzinfo=timezone.utc)
# How long a run's admission waits for the endpoint's model list.
LIST_TIMEOUT_S = 3.0


@dataclass(frozen=True)
class ModelChoice:
    """`model` is what the run uses; `replaced` the preferred model the endpoint
    no longer offers (None: no switch). `model` is None when the endpoint offers
    none of the candidates."""

    model: str | None
    replaced: str | None = None


async def offered_models(catalog: ModelCatalog | None) -> frozenset[str] | None:
    """The ids the endpoint offers now; None when that is not known (no catalog,
    the list could not be read, or it came back empty)."""
    if catalog is None:
        return None
    try:
        # Admission waits for it: an endpoint that does not answer quickly counts as "not known".
        items = await asyncio.wait_for(catalog.list_models(), LIST_TIMEOUT_S)
    except Exception as exc:  # noqa: BLE001 - an unreadable list means "not known", never a failure
        logger.warning("model list unavailable for the model choice: %s", exc)
        return None
    ids = frozenset(item.id for item in items)
    return ids or None


def refused_models(runs: Iterable[Run]) -> frozenset[str]:
    """Models whose latest finished run among `runs` failed because the endpoint
    refused the model (`Run.error_detail` keeps the endpoint's answer)."""
    latest: dict[str, Run] = {}
    for run in runs:
        model = run.options.llm_model
        if not model or run.status not in (RunStatus.succeeded, RunStatus.failed):
            continue
        if run.kind == RunKind.export and run.status == RunStatus.succeeded:
            continue  # an export usually asks no model: its success says nothing about one
        seen = latest.get(model)
        if seen is None or (run.finished_at or _EPOCH) > (seen.finished_at or _EPOCH):
            latest[model] = run
    return frozenset(
        model
        for model, run in latest.items()
        if run.status == RunStatus.failed and model_refused(run.error_detail, model)
    )


def choose_model(
    candidates: Sequence[str | None],
    *,
    offered: frozenset[str] | None,
    refused: frozenset[str] = frozenset(),
) -> ModelChoice:
    """The first candidate the endpoint offers and that did not just fail as
    unavailable. `candidates[0]` is the preferred model; `replaced` names it
    when another one is chosen."""
    ordered = list(dict.fromkeys(c.strip() for c in candidates if c and c.strip()))
    if not ordered:
        return ModelChoice(model=None)
    preferred = ordered[0]
    for model in ordered:
        if model in refused or (offered is not None and model not in offered):
            continue
        return ModelChoice(model=model, replaced=None if model == preferred else preferred)
    return ModelChoice(model=None, replaced=preferred)


def model_unavailable_message(model: str) -> str:
    """What to tell the author when the endpoint does not offer `model`, the
    project's model (the one they can change)."""
    shown = model if len(model) <= 120 else model[:117] + "..."
    return f'The model "{shown}" is not available on the LLM endpoint. Choose another model in the project settings.'


def switch_message(replaced: str, model: str) -> str:
    """The run event naming a switch."""
    return f'The LLM endpoint no longer offers the model "{replaced}"; this run uses "{model}".'
