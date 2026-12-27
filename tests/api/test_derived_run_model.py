"""Issue #433: the model of a run built on an earlier one (a section regenerate,
a citation check, an export, a retry). The base run's model while the LLM
endpoint offers it; then the project's, then the deployment's; the run's own
`options.llmModel` and its first event say which model ran."""

from __future__ import annotations

import uuid
from dataclasses import replace as dataclass_replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from api.application.model_choice import ModelChoice, choose_model, refused_models
from api.application.run_errors import describe_cli_failure
from api.core.settings import default_llm_model, get_settings
from api.domain.models import LlmModelInfo, Run, RunKind, RunOptions, RunStatus
from api.infrastructure.cli import book_command
from api.infrastructure.db.run_repository import SqlAlchemyRunRepository
from api.infrastructure.storage.memory import InMemoryFileStorage
from api.presentation.deps import get_model_catalog
from tests.api.test_regenerate_and_export import (
    _create_node,
    _create_project,
    _drive_generation,
    _run_full,
    _settings,
)

OLD = "gateway/retired-model"
NEW = "gateway/current-model"
INVALID_MODEL = (
    "Error code: 400 - {'error': {'message': 'litellm.BadRequestError: Invalid model name passed in "
    "model=gateway/retired-model', 'type': None, 'param': None, 'code': '400'}}"
)


class _Catalog:
    def __init__(self, *ids: str) -> None:
        self.ids = ids

    async def list_models(self) -> list[LlmModelInfo]:
        return [LlmModelInfo(id=i) for i in self.ids]


def _run(model: str, status: RunStatus, *, detail: str | None = None, minutes: int = 0) -> Run:
    return Run(
        id=uuid.uuid4(), project_id=uuid.uuid4(), kind=RunKind.regenerate_section, status=status,
        options=RunOptions(outline="project", llm_model=model), base_run_id=None, target_node_id=None,
        target_node_previous_status=None, work_dir="/runs/x", exit_code=None, error=None,
        cancel_requested=False, locked_by=None, heartbeat_at=None,
        queued_at=datetime(2026, 12, 26, tzinfo=timezone.utc), started_at=None,
        finished_at=datetime(2026, 12, 26, tzinfo=timezone.utc) + timedelta(minutes=minutes),
        total_tokens=None, total_cost_usd=None, error_detail=detail,
    )


# ----------------------------------------------------------------- the choice
def test_the_base_model_is_kept_while_the_endpoint_offers_it() -> None:
    assert choose_model([OLD, NEW], offered=frozenset({OLD, NEW})) == ModelChoice(OLD)


def test_a_retired_base_model_gives_way_to_the_next_offered_one() -> None:
    assert choose_model([OLD, NEW, "d"], offered=frozenset({NEW, "d"})) == ModelChoice(NEW, replaced=OLD)
    assert choose_model([OLD, NEW, "d"], offered=frozenset({"d"})) == ModelChoice("d", replaced=OLD)
    assert choose_model([OLD, NEW], offered=frozenset({"x"})) == ModelChoice(None, replaced=OLD)


def test_without_a_model_list_only_a_refusal_switches() -> None:
    assert choose_model([OLD, NEW], offered=None) == ModelChoice(OLD)
    assert choose_model([OLD, NEW], offered=None, refused=frozenset({OLD})) == ModelChoice(NEW, replaced=OLD)
    assert choose_model([None, " ", NEW], offered=None) == ModelChoice(NEW)
    assert choose_model([OLD, OLD], offered=frozenset(), refused=frozenset({OLD})) == ModelChoice(None, replaced=OLD)


def test_a_model_is_refused_only_when_its_latest_run_failed_on_the_model() -> None:
    assert refused_models([_run(OLD, RunStatus.failed, detail=INVALID_MODEL)]) == {OLD}
    # a later success with the same model wins over the earlier refusal
    assert refused_models([
        _run(OLD, RunStatus.failed, detail=INVALID_MODEL, minutes=1), _run(OLD, RunStatus.succeeded, minutes=2),
    ]) == frozenset()
    # any other failure says nothing about the model
    assert refused_models([_run(OLD, RunStatus.failed, detail="Error code: 429 - rate limited")]) == frozenset()
    assert refused_models([_run(OLD, RunStatus.failed, detail="Error code: 403 - Model is blocked")]) == {OLD}
    assert refused_models([_run(OLD, RunStatus.queued, detail=INVALID_MODEL)]) == frozenset()
    # A 403/404 about something else is not a refusal of the model (review of #440).
    for other in (
        "Error code: 403 - {'error': {'message': 'Your input was flagged by moderation'}}",
        "Error code: 404 - {'error': {'message': 'No endpoints found matching your data policy'}}",
        "Error code: 400 - {'error': {'message': 'Invalid model name passed in model=embed-old'}}",
    ):
        assert refused_models([_run(OLD, RunStatus.failed, detail=other)]) == frozenset(), other
    # An export's success asks no model, so it does not clear a refusal.
    export = dataclass_replace(_run(OLD, RunStatus.succeeded, minutes=5), kind=RunKind.export)
    assert refused_models([_run(OLD, RunStatus.failed, detail=INVALID_MODEL), export]) == {OLD}


def test_the_failure_hint_of_a_derived_run_names_what_helps() -> None:
    full = describe_cli_failure(INVALID_MODEL, exit_code=1, llm_model=OLD)
    assert full.message.endswith("Pick a different model in the project settings or the run dialog and retry.")
    derived = describe_cli_failure(INVALID_MODEL, exit_code=1, llm_model=OLD, run_dialog=False)
    assert derived.message.endswith("Pick a different model in the project settings and retry.")
    other = describe_cli_failure(
        "Error code: 400 - {'error': {'message': 'context length exceeded'}}", exit_code=1, llm_model=OLD,
        run_dialog=False,
    )
    assert other.message.endswith("Start a full run with a different model.")


# ---------------------------------------------------------------- over HTTP
async def _book(app, authed_client: AsyncClient, session_factory, file_storage, tmp_path: Path):
    settings = _settings(tmp_path)
    app.dependency_overrides[get_settings] = lambda: settings
    project_id = (await _create_project(authed_client))["id"]
    node = await _create_node(authed_client, project_id, "Chapter A")
    base = await _run_full(authed_client, project_id, session_factory, file_storage, settings, llmModel=OLD)
    patched = await authed_client.patch(f"/api/v1/projects/{project_id}", json={"llmModel": NEW})
    assert patched.status_code == 200, patched.text
    return settings, project_id, node, base


async def _events(authed_client: AsyncClient, run_id: str) -> list[dict]:
    response = await authed_client.get(f"/api/v1/runs/{run_id}/events?limit=1000")
    assert response.status_code == 200
    return response.json()["items"]


async def test_a_regenerate_keeps_the_base_runs_model_while_it_is_offered(
    app, authed_client: AsyncClient, session_factory: async_sessionmaker[AsyncSession],
    file_storage: InMemoryFileStorage, tmp_path: Path,
) -> None:
    _settings_, project_id, node, _base = await _book(app, authed_client, session_factory, file_storage, tmp_path)
    app.dependency_overrides[get_model_catalog] = lambda: _Catalog(OLD, NEW)
    regen = await authed_client.post(f"/api/v1/projects/{project_id}/outline/{node['id']}/regenerate", json={})
    assert regen.status_code == 202, regen.text
    assert regen.json()["options"]["llmModel"] == OLD
    assert await _events(authed_client, regen.json()["id"]) == []


async def test_a_regenerate_takes_the_projects_model_once_the_base_runs_is_retired(
    app, authed_client: AsyncClient, session_factory: async_sessionmaker[AsyncSession],
    file_storage: InMemoryFileStorage, tmp_path: Path,
) -> None:
    settings, project_id, node, _base = await _book(app, authed_client, session_factory, file_storage, tmp_path)
    app.dependency_overrides[get_model_catalog] = lambda: _Catalog(NEW)
    regen = await authed_client.post(f"/api/v1/projects/{project_id}/outline/{node['id']}/regenerate", json={})
    assert regen.status_code == 202, regen.text
    assert regen.json()["options"]["llmModel"] == NEW
    (event,) = await _events(authed_client, regen.json()["id"])
    assert (event["seq"], event["level"], event["stage"]) == (1, "warning", "setup")
    assert OLD in event["message"] and NEW in event["message"]
    assert event["payload"] == {"llmModel": NEW, "replacedModel": OLD}
    # The worker numbers its events after it.
    finished = await _drive_generation(regen.json()["id"], session_factory, file_storage, settings)
    assert finished.status.value == "succeeded", finished.error
    events = await _events(authed_client, regen.json()["id"])
    assert events[0]["message"] == event["message"] and len(events) > 1


async def test_a_regenerate_is_refused_when_the_endpoint_offers_none_of_the_models(
    app, authed_client: AsyncClient, session_factory: async_sessionmaker[AsyncSession],
    file_storage: InMemoryFileStorage, tmp_path: Path,
) -> None:
    _settings_, project_id, node, _base = await _book(app, authed_client, session_factory, file_storage, tmp_path)
    app.dependency_overrides[get_model_catalog] = lambda: _Catalog("gateway/something-else")
    regen = await authed_client.post(f"/api/v1/projects/{project_id}/outline/{node['id']}/regenerate", json={})
    assert regen.status_code == 409, regen.text
    assert regen.json()["code"] == "llm_model_unavailable"
    assert NEW in regen.json()["detail"] and "project settings" in regen.json()["detail"]
    after = await authed_client.get(f"/api/v1/projects/{project_id}/outline/{node['id']}")
    assert after.json()["status"] != "drafting"


async def test_an_export_keeps_its_model_when_none_is_offered_and_switches_when_one_is(
    app, authed_client: AsyncClient, session_factory: async_sessionmaker[AsyncSession],
    file_storage: InMemoryFileStorage, tmp_path: Path,
) -> None:
    settings, _project_id, _node, base = await _book(app, authed_client, session_factory, file_storage, tmp_path)
    app.dependency_overrides[get_model_catalog] = lambda: _Catalog("gateway/something-else")
    export = await authed_client.post(f"/api/v1/runs/{base['id']}/exports", json={"format": "latex"})
    assert export.status_code == 202, export.text
    assert export.json()["options"]["llmModel"] == OLD
    finished = await _drive_generation(export.json()["id"], session_factory, file_storage, settings)
    assert finished.status.value == "succeeded", finished.error

    app.dependency_overrides[get_model_catalog] = lambda: _Catalog(default_llm_model(settings))
    export = await authed_client.post(f"/api/v1/runs/{base['id']}/exports", json={"format": "latex"})
    assert export.status_code == 202, export.text
    assert export.json()["options"]["llmModel"] == default_llm_model(settings)


async def test_a_model_the_endpoint_refused_is_left_out_though_the_list_still_shows_it(
    app, authed_client: AsyncClient, session_factory: async_sessionmaker[AsyncSession],
    file_storage: InMemoryFileStorage, tmp_path: Path, monkeypatch,
) -> None:
    settings, project_id, node, _base = await _book(app, authed_client, session_factory, file_storage, tmp_path)
    app.dependency_overrides[get_model_catalog] = lambda: _Catalog(OLD, NEW)
    first = await authed_client.post(f"/api/v1/projects/{project_id}/outline/{node['id']}/regenerate", json={})
    assert first.status_code == 202 and first.json()["options"]["llmModel"] == OLD
    # The endpoint refuses the model its list still shows (a stale list, a blocked model).
    monkeypatch.setenv("FAKE_CLI_FAIL_ERROR", INVALID_MODEL)
    monkeypatch.setattr(book_command, "ENV_ALLOWLIST", book_command.ENV_ALLOWLIST + ("FAKE_CLI_FAIL_ERROR",))
    failed = await _drive_generation(first.json()["id"], session_factory, file_storage, settings)
    assert failed.status == RunStatus.failed
    assert failed.error.endswith("Pick a different model in the project settings and retry.")
    monkeypatch.delenv("FAKE_CLI_FAIL_ERROR")
    second = await authed_client.post(f"/api/v1/projects/{project_id}/outline/{node['id']}/regenerate", json={})
    assert second.status_code == 202, second.text
    assert second.json()["options"]["llmModel"] == NEW
    finished = await _drive_generation(second.json()["id"], session_factory, file_storage, settings)
    assert finished.status.value == "succeeded", finished.error


async def test_a_retry_of_a_run_the_endpoint_refused_takes_the_projects_model(
    app, authed_client: AsyncClient, session_factory: async_sessionmaker[AsyncSession],
    file_storage: InMemoryFileStorage, tmp_path: Path,
) -> None:
    settings = _settings(tmp_path)
    app.dependency_overrides[get_settings] = lambda: settings
    project_id = (await _create_project(authed_client, llmModel=OLD))["id"]
    await _create_node(authed_client, project_id, "Chapter A")
    base = await _run_full(authed_client, project_id, session_factory, file_storage, settings)
    async with session_factory() as session:
        repo = SqlAlchemyRunRepository(session)
        run = await repo.get(uuid.UUID(base["id"]))
        assert run is not None and run.options.llm_model == OLD
        await repo.update(dataclass_replace(run, status=RunStatus.failed, exit_code=1, error_detail=INVALID_MODEL))
    patched = await authed_client.patch(f"/api/v1/projects/{project_id}", json={"llmModel": NEW})
    assert patched.status_code == 200, patched.text
    retry = await authed_client.post(f"/api/v1/runs/{base['id']}/retry")
    assert retry.status_code == 202, retry.text
    assert retry.json()["options"]["llmModel"] == NEW
    (event,) = await _events(authed_client, retry.json()["id"])
    assert event["payload"] == {"llmModel": NEW, "replacedModel": OLD}


async def test_a_citation_check_takes_the_projects_model_once_the_base_runs_is_retired(
    app, authed_client: AsyncClient, session_factory: async_sessionmaker[AsyncSession],
    file_storage: InMemoryFileStorage, tmp_path: Path,
) -> None:
    _settings_, project_id, node, _base = await _book(app, authed_client, session_factory, file_storage, tmp_path)
    app.dependency_overrides[get_model_catalog] = lambda: _Catalog(NEW)
    check = await authed_client.post(f"/api/v1/projects/{project_id}/citation-checks", json={"nodeId": node["id"]})
    assert check.status_code == 202, check.text
    assert check.json()["options"]["llmModel"] == NEW
    (event,) = await _events(authed_client, check.json()["id"])
    assert event["payload"] == {"llmModel": NEW, "replacedModel": OLD}
