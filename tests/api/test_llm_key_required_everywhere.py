"""Issue #481: under `LLM_KEY_POLICY=required` a person with no stored key is refused, before any
model call and before anything changes, at every action that would call a model on their behalf:
409 `llm_key_required`, the one message that sends them to their account settings."""
from __future__ import annotations

from pathlib import Path

import pytest
from cryptography.fernet import Fernet
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from api.application import runs as runs_module
from api.application.runs import LLM_KEY_REQUIRED_MESSAGE
from api.application.run_errors import describe_cli_failure
from api.core.settings import get_settings
from api.infrastructure.storage.memory import InMemoryFileStorage
from test_regenerate_and_export import _create_node, _create_project, _run_full, _settings
from test_run_retry import _fail_run


async def _runs(client: AsyncClient, project_id: str) -> list[dict]:
    response = await client.get(f"/api/v1/projects/{project_id}/runs?limit=200")
    assert response.status_code == 200, response.text
    return response.json()["items"]


def _refused(response) -> None:
    assert response.status_code == 409, response.text
    body = response.json()
    assert body["code"] == "llm_key_required"
    assert body["detail"] == LLM_KEY_REQUIRED_MESSAGE


async def test_every_model_call_refuses_a_person_without_a_key(
    app,
    authed_client: AsyncClient,
    revision_runner,
    session_factory: async_sessionmaker[AsyncSession],
    file_storage: InMemoryFileStorage,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fernet = Fernet.generate_key().decode()
    optional = _settings(tmp_path, llm_key_encryption_key=fernet, llm_key_policy="optional")
    app.dependency_overrides[get_settings] = lambda: optional
    project_id = (await _create_project(authed_client, chapterDigests=True))["id"]
    node = await _create_node(authed_client, project_id, "Chapter A")
    base = await _run_full(authed_client, project_id, session_factory, file_storage, optional)
    failed = await _run_full(authed_client, project_id, session_factory, file_storage, optional)
    await _fail_run(session_factory, failed["id"])

    required = optional.model_copy(update={"llm_key_policy": "required"})
    app.dependency_overrides[get_settings] = lambda: required
    monkeypatch.setattr(runs_module, "_vision_unavailable", lambda: None)
    before = await _runs(authed_client, project_id)
    section = f"/api/v1/projects/{project_id}/outline/{node['id']}"

    _refused(await authed_client.post(f"/api/v1/projects/{project_id}/runs", json={}))
    _refused(await authed_client.post(f"{section}/regenerate", json={}))
    _refused(await authed_client.post(f"/api/v1/runs/{base['id']}/exports", json={"format": "docx"}))
    _refused(await authed_client.post(f"/api/v1/runs/{failed['id']}/retry"))
    _refused(await authed_client.post(f"/api/v1/projects/{project_id}/outline/proposals", json={}))
    _refused(await authed_client.post(f"/api/v1/projects/{project_id}/citation-checks", json={}))
    _refused(await authed_client.post(f"/api/v1/projects/{project_id}/digest-runs", json={}))
    _refused(await authed_client.post(f"/api/v1/projects/{project_id}/alt-text-runs", json={}))
    _refused(await authed_client.post(f"{section}/revisions", json={"instruction": "Shorter."}))
    _refused(await authed_client.post(f"{section}/revisions", json={"verb": "proofread"}))
    _refused(await authed_client.post(f"{section}/revisions", json={"verb": "rewrite", "instruction": "Again."}))
    _refused(await authed_client.post(f"{section}/proofread"))

    # Nothing was queued, and no suggestion was made.
    assert await _runs(authed_client, project_id) == before
    assert revision_runner.running_jobs == 0
    comments = (await authed_client.get(f"{section}/comments?limit=200")).json()["items"]
    assert [c for c in comments if c["kind"] == "suggestion"] == []

    # With a key stored, the same person may.
    stored = await authed_client.put("/api/v1/auth/me/llm-key", json={"apiKey": "sk-own-key-1234"})
    assert stored.status_code == 200
    assert (await authed_client.post(f"/api/v1/projects/{project_id}/runs", json={})).status_code == 202


async def test_a_refused_proposal_leaves_the_waiting_one_alone(
    app, authed_client: AsyncClient, tmp_path: Path
) -> None:
    fernet = Fernet.generate_key().decode()
    optional = _settings(tmp_path, llm_key_encryption_key=fernet, llm_key_policy="optional")
    app.dependency_overrides[get_settings] = lambda: optional
    project_id = (await _create_project(authed_client))["id"]
    url = f"/api/v1/projects/{project_id}/outline/proposals"
    first = await authed_client.post(url, json={})
    assert first.status_code == 202, first.text

    app.dependency_overrides[get_settings] = lambda: optional.model_copy(update={"llm_key_policy": "required"})
    _refused(await authed_client.post(url, json={}))
    assert (await authed_client.get(f"/api/v1/runs/{first.json()['id']}")).json()["status"] == "queued"


RAW_401 = "Error code: 401 - {'error': {'message': 'Authentication Error, Invalid proxy server token passed.', 'code': '401'}}"


def test_a_rejected_own_key_points_to_the_account_settings() -> None:
    own = describe_cli_failure(RAW_401, exit_code=1, llm_model="m", own_key=True)
    assert "rejected your API key" in own.message and "account settings" in own.message
    shared = describe_cli_failure(RAW_401, exit_code=1, llm_model="m")
    assert "deployment's API key" in shared.message and "account settings" not in shared.message
