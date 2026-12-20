"""A project's "Extended reviews" setting (issue #249): the flag on the project,
on every run kind's options, and `--extended-reviews` on the CLI command."""

from __future__ import annotations

from pathlib import Path

from httpx import AsyncClient

from api.core.settings import Settings
from api.domain.models import RunOptions
from api.infrastructure.cli.book_command import build_command


async def _create(client: AsyncClient, **body) -> dict:
    response = await client.post("/api/v1/projects", json={"title": "Services", "topic": "Service science", **body})
    assert response.status_code == 201, response.text
    return response.json()


async def test_off_by_default_and_round_trips(authed_client: AsyncClient) -> None:
    project = await _create(authed_client)
    assert project["extendedReviews"] is False
    url = f"/api/v1/projects/{project['id']}"
    assert (await authed_client.patch(url, json={"extendedReviews": True})).json()["extendedReviews"] is True
    assert (await authed_client.get(url)).json()["extendedReviews"] is True
    # Another field alone, or an explicit null, leaves it as it is.
    assert (await authed_client.patch(url, json={"subtitle": "x"})).json()["extendedReviews"] is True
    response = await authed_client.patch(url, json={"extendedReviews": None})
    assert response.status_code == 200 and response.json()["extendedReviews"] is True
    assert (await authed_client.patch(url, json={"extendedReviews": False})).json()["extendedReviews"] is False
    assert (await authed_client.patch(url, json={"extendedReviews": "maybe"})).status_code == 422


async def test_create_and_duplicate_keep_it(authed_client: AsyncClient) -> None:
    project = await _create(authed_client, extendedReviews=True)
    assert project["extendedReviews"] is True
    copy = await authed_client.post(f"/api/v1/projects/{project['id']}/duplicate")
    assert copy.status_code == 201 and copy.json()["extendedReviews"] is True


async def test_a_run_takes_the_projects_setting(authed_client: AsyncClient) -> None:
    project = await _create(authed_client)
    run = await authed_client.post(f"/api/v1/projects/{project['id']}/runs", json={})
    assert run.status_code == 202, run.text
    assert run.json()["options"]["extendedReviews"] is False
    await authed_client.patch(f"/api/v1/projects/{project['id']}", json={"extendedReviews": True})
    await authed_client.post(f"/api/v1/runs/{run.json()['id']}/cancel")
    run = await authed_client.post(f"/api/v1/projects/{project['id']}/runs", json={})
    assert run.status_code == 202, run.text
    assert run.json()["options"]["extendedReviews"] is True


def test_the_cli_command_forwards_it(tmp_path: Path) -> None:
    settings = Settings(cli_python="python3", cli_entrypoint="run_engine.py", repo_root="/repo")
    argv, _env, _cwd = build_command(tmp_path, RunOptions(outline="project", extended_reviews=True), settings)
    assert "--extended-reviews" in argv
    argv, _env, _cwd = build_command(tmp_path, RunOptions(outline="project"), settings)
    assert "--extended-reviews" not in argv


def test_every_cli_the_api_can_run_accepts_the_flag(tmp_path: Path) -> None:
    """The engine, the legacy CLI (`main.py`) and the e2e stack's fake CLI all parse the
    argv `build_command` makes with the setting on (a flag one of them rejects fails every run)."""
    import main as legacy_cli
    from engine.cli import build_parser
    from tests.api import fake_cli

    settings = Settings(cli_python="python3", cli_entrypoint="run_engine.py", repo_root="/repo")
    argv, _env, _cwd = build_command(tmp_path, RunOptions(outline="project", extended_reviews=True), settings)
    args = argv[2:]
    assert fake_cli.parse_args(args).extended_reviews is True
    assert legacy_cli.parse_args(args).extended_reviews is True
    assert build_parser().parse_args(args).extended_reviews is True
