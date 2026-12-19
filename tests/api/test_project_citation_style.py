"""A project's citation style (issue #176): the setting, the style list, and
`--citation-style` on the CLI command of every run kind."""

from __future__ import annotations

from pathlib import Path

from httpx import AsyncClient

from api.core.settings import Settings
from api.domain.models import RunOptions
from api.infrastructure.cli.book_command import build_command
from engine.assemble.styles import available_styles


async def _create(client: AsyncClient, **body) -> dict:
    response = await client.post("/api/v1/projects", json={"title": "Services", "topic": "Service science", **body})
    assert response.status_code == 201, response.text
    return response.json()


async def test_the_style_list_is_the_engines(authed_client: AsyncClient) -> None:
    response = await authed_client.get("/api/v1/citation-styles")
    assert response.status_code == 200
    styles = response.json()
    assert [style["id"] for style in styles] == [s.id for s in available_styles() if s.format != "note"]
    assert "chicago-notes-bibliography" not in [style["id"] for style in styles]  # notes styles are not offered
    by_id = {style["id"]: style for style in styles}
    assert by_id["apa"]["format"] == "author-date"
    assert by_id["ieee"]["format"] == "numeric"
    assert all(style["title"] for style in styles)


async def test_a_new_project_has_no_style_so_the_language_default_applies(authed_client: AsyncClient) -> None:
    project = await _create(authed_client)
    assert project["citationStyle"] is None


async def test_style_round_trip_with_aliases_stored_canonical(authed_client: AsyncClient) -> None:
    project = await _create(authed_client, citationStyle="harvard")
    assert project["citationStyle"] == "harvard-cite-them-right"
    url = f"/api/v1/projects/{project['id']}"
    response = await authed_client.patch(url, json={"citationStyle": "apa"})
    assert response.status_code == 200 and response.json()["citationStyle"] == "apa"
    assert (await authed_client.get(url)).json()["citationStyle"] == "apa"
    # Another field alone leaves the style as it is; null clears it.
    assert (await authed_client.patch(url, json={"subtitle": "x"})).json()["citationStyle"] == "apa"
    assert (await authed_client.patch(url, json={"citationStyle": None})).json()["citationStyle"] is None


async def test_unknown_styles_are_rejected(authed_client: AsyncClient) -> None:
    project = await _create(authed_client)
    url = f"/api/v1/projects/{project['id']}"
    for value in ("nope", "../apa", ""):
        assert (await authed_client.patch(url, json={"citationStyle": value})).status_code == 422, value
    # Case and surrounding spaces are normalised, not rejected.
    assert (await authed_client.patch(url, json={"citationStyle": " APA "})).json()["citationStyle"] == "apa"
    response = await authed_client.post("/api/v1/projects", json={"title": "x", "topic": "y", "citationStyle": "nope"})
    assert response.status_code == 422


async def test_a_duplicate_keeps_the_style(authed_client: AsyncClient) -> None:
    project = await _create(authed_client, citationStyle="ieee")
    copy = await authed_client.post(f"/api/v1/projects/{project['id']}/duplicate")
    assert copy.status_code == 201 and copy.json()["citationStyle"] == "ieee"


async def test_a_run_takes_the_projects_style(authed_client: AsyncClient) -> None:
    project = await _create(authed_client, citationStyle="apa")
    run = await authed_client.post(f"/api/v1/projects/{project['id']}/runs", json={})
    assert run.status_code == 202, run.text
    assert run.json()["options"]["citationStyle"] == "apa"


def test_the_cli_command_forwards_the_style(tmp_path: Path) -> None:
    settings = Settings(cli_python="python3", cli_entrypoint="run_engine.py", repo_root="/repo")
    argv, _env, _cwd = build_command(tmp_path, RunOptions(outline="project", output_format="pdf", citation_style="apa"), settings)
    assert argv[argv.index("--citation-style") + 1] == "apa"
    argv, _env, _cwd = build_command(tmp_path, RunOptions(outline="project", output_format="pdf"), settings)
    assert "--citation-style" not in argv
