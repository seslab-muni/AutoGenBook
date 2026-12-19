"""Project output language and the two-field project creation (issue #185)."""

from __future__ import annotations

from typing import get_args

from httpx import AsyncClient

from api.presentation.schemas.projects import LanguageCode
from engine.spec.language import LANGUAGE_NAMES


def test_the_api_offers_exactly_the_engine_languages() -> None:
    assert set(get_args(LanguageCode)) == set(LANGUAGE_NAMES)


async def _create(client: AsyncClient, **body) -> dict:
    response = await client.post("/api/v1/projects", json=body)
    assert response.status_code == 201, response.text
    return response.json()


async def test_title_and_topic_are_enough_and_the_language_is_detected(authed_client: AsyncClient) -> None:
    project = await _create(authed_client, title="Úvod do služeb", topic="Řízení služeb a jejich kvality ve veřejné správě")
    assert project["language"] == "cs"
    assert project["subtitle"] == ""
    assert project["authors"] and all(author.strip() for author in project["authors"])


async def test_a_new_project_takes_the_owners_last_language(authed_client: AsyncClient) -> None:
    await _create(authed_client, title="Kniha", topic="Cokoli", language="cs")
    project = await _create(authed_client, title="Service science", topic="An introduction to service systems for students")
    assert project["language"] == "cs"


async def test_language_is_editable_and_reaches_the_spec(authed_client: AsyncClient) -> None:
    project = await _create(authed_client, title="Statistics", topic="Statistics for the social sciences", language="en")
    response = await authed_client.patch(f"/api/v1/projects/{project['id']}", json={"language": "de"})
    assert response.status_code == 200 and response.json()["language"] == "de"
    spec = await authed_client.get(f"/api/v1/projects/{project['id']}/spec")
    assert "Language: de" in spec.text
    structure = await authed_client.get(f"/api/v1/projects/{project['id']}/spec", params={"format": "json"})
    assert structure.json()["language"] == "de"
    assert (await authed_client.patch(f"/api/v1/projects/{project['id']}", json={"language": "xx"})).status_code == 422


async def test_a_deleted_projects_language_is_not_a_default(authed_client: AsyncClient) -> None:
    old = await _create(authed_client, title="Kniha", topic="Cokoli", language="de")
    assert (await authed_client.delete(f"/api/v1/projects/{old['id']}")).status_code == 204
    project = await _create(authed_client, title="Service science", topic="An introduction to service systems for students")
    assert project["language"] == "en"


async def test_a_project_without_a_language_renders_the_spec_as_before(
    authed_client: AsyncClient, session_factory
) -> None:
    from sqlalchemy import update

    from api.infrastructure.db.models import ProjectRecord

    project = await _create(authed_client, title="Legacy", topic="A project from before languages")
    async with session_factory() as session:
        await session.execute(update(ProjectRecord).where(ProjectRecord.title == "Legacy").values(language=None))
        await session.commit()
    spec = await authed_client.get(f"/api/v1/projects/{project['id']}/spec")
    assert "Language:" not in spec.text
    structure = await authed_client.get(f"/api/v1/projects/{project['id']}/spec", params={"format": "json"})
    assert "language" not in structure.json()
