"""Chapter digests and the glossary (issue #449): runs draft a chapter's summary and key terms
when the project asks for it, a person's edit is never replaced by a run, a `digest` run the
author starts redrafts them, every write is a version, the glossary shows conflicts, exports
print the authors' digests and count them in the statement of AI use, and every route keeps
the access rules."""

from __future__ import annotations

import json
import uuid
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from api.application.runs import GenerationService
from api.core.settings import get_settings
from api.infrastructure.db.comment_repository import SqlAlchemyCommentRepository
from api.infrastructure.db.digest_repository import SqlAlchemyDigestRepository
from api.infrastructure.db.file_repository import SqlAlchemyFileRepository
from api.infrastructure.db.outline_repository import SqlAlchemyOutlineRepository
from api.infrastructure.db.provenance_repository import SqlAlchemyProvenanceRepository
from api.infrastructure.db.repositories import SqlAlchemyProjectRepository
from api.infrastructure.db.run_artifact_repository import SqlAlchemyRunArtifactRepository
from api.infrastructure.db.run_repository import SqlAlchemyRunEventRepository, SqlAlchemyRunRepository
from api.infrastructure.db.source_repository import SqlAlchemySourceRepository
from api.infrastructure.queue.postgres import SqlAlchemyRunQueue
from api.infrastructure.storage.memory import InMemoryFileStorage
from engine.digest import basis_hash
from tests.api.conftest import share
from test_regenerate_and_export import _create_node, _create_project, _settings
import fake_cli


async def _drive(run_id: str, session_factory, storage, settings, *, digests: bool = True):
    async with session_factory() as session:
        run = await SqlAlchemyRunQueue(session).claim("test-worker")
        assert run is not None and str(run.id) == run_id
        service = GenerationService(
            run_repository=SqlAlchemyRunRepository(session),
            run_event_repository=SqlAlchemyRunEventRepository(session),
            run_queue=SqlAlchemyRunQueue(session),
            project_repository=SqlAlchemyProjectRepository(session),
            outline_repository=SqlAlchemyOutlineRepository(session),
            source_repository=SqlAlchemySourceRepository(session),
            file_repository=SqlAlchemyFileRepository(session),
            file_storage=storage,
            run_artifact_repository=SqlAlchemyRunArtifactRepository(session),
            comment_repository=SqlAlchemyCommentRepository(session),
            settings=settings,
            drain_poll_interval_s=0.05,
            worker_id="test-worker",
            provenance=SqlAlchemyProvenanceRepository(session),
            digests=SqlAlchemyDigestRepository(session) if digests else None,
        )
        return await service.execute(run)


async def _book(client: AsyncClient, session_factory, storage, settings, *, digests: bool = True) -> tuple[str, dict, dict, dict]:
    """Two chapters (A with sections A.1 and A.2, B a section itself) and a succeeded full run."""
    project = await _create_project(client, chapterDigests=digests)
    pid = project["id"]
    chapter_a = await _create_node(client, pid, "Chapter A")
    await _create_node(client, pid, "Section A.1", parentId=chapter_a["id"])
    await _create_node(client, pid, "Section A.2", parentId=chapter_a["id"])
    chapter_b = await _create_node(client, pid, "Chapter B")
    response = await client.post(f"/api/v1/projects/{pid}/runs", json={"outline": "project"})
    assert response.status_code == 202, response.text
    assert response.json()["options"]["digests"] is digests
    finished = await _drive(response.json()["id"], session_factory, storage, settings)
    assert finished.status.value == "succeeded", finished.error
    return pid, chapter_a, chapter_b, response.json()


async def _digests(client: AsyncClient, pid: str) -> dict[str, dict]:
    response = await client.get(f"/api/v1/projects/{pid}/digests")
    assert response.status_code == 200, response.text
    return {d["nodeId"]: d for d in response.json()["items"]}


async def _events(client: AsyncClient, run_id: str) -> list[str]:
    return [e["message"] for e in (await client.get(f"/api/v1/runs/{run_id}/events?limit=500")).json()["items"]]


def test_the_fake_cli_hashes_like_the_engine() -> None:
    assert fake_cli._basis(["a\r\n", " b"]) == basis_hash(["a", "b"])


async def test_a_full_run_drafts_digests_and_a_person_owns_them_after_an_edit(
    app, authed_client: AsyncClient, session_factory: async_sessionmaker[AsyncSession],
    file_storage: InMemoryFileStorage, tmp_path: Path, seeded_user,
) -> None:
    settings = _settings(tmp_path)
    app.dependency_overrides[get_settings] = lambda: settings
    pid, chapter_a, chapter_b, run = await _book(authed_client, session_factory, file_storage, settings)
    digests = await _digests(authed_client, pid)
    assert list(digests) == [chapter_a["id"], chapter_b["id"]]  # book order
    a = digests[chapter_a["id"]]
    assert (a["origin"], a["drafted"], a["stale"], a["runId"]) == ("system", True, False, run["id"])
    assert a["summary"] == "Summary of 1-1. Summary of 1-2."
    [term] = a["terms"]
    outline = (await authed_client.get(f"/api/v1/projects/{pid}/outline")).json()["items"]
    section_a1 = next(n for n in outline if n["title"] == "Section A.1")
    assert (term["term"], term["nodeId"], term["support"]) == ("fake term 1", section_a1["id"], "supported")
    assert a["checks"]["stats"]["terms"] == {"drafted": 2, "kept": 1, "quote_not_found": 1}

    # The author edits the summary and adds a term; saves of one session are one version.
    body = {"summary": "My own summary.", "terms": [
        {"term": "fake term 1", "definition": "What the author says.", "nodeId": section_a1["id"]},
        {"term": "service", "definition": "Applied competences.", "nodeId": None},
    ], "expectedContentHash": a["contentHash"], "editSession": "tab-1"}
    saved = await authed_client.put(f"/api/v1/projects/{pid}/digests/{chapter_a['id']}", json=body)
    assert saved.status_code == 200, saved.text
    assert (saved.json()["origin"], saved.json()["editedBy"]) == ("person", seeded_user.display_name)
    again = await authed_client.put(
        f"/api/v1/projects/{pid}/digests/{chapter_a['id']}",
        json=body | {"summary": "My own summary, better.", "expectedContentHash": saved.json()["contentHash"]},
    )
    assert again.status_code == 200
    stale = await authed_client.put(f"/api/v1/projects/{pid}/digests/{chapter_a['id']}", json=body)
    assert stale.status_code == 409 and stale.json()["code"] == "content_conflict"
    versions = (await authed_client.get(f"/api/v1/projects/{pid}/digests/{chapter_a['id']}/versions")).json()["items"]
    assert [(v["kind"], v["origin"]) for v in versions] == [("edit", "person"), ("run", "system")]
    assert versions[0]["summary"] == "My own summary, better."

    # A second full run redrafts B, keeps the person's A and says so.
    second = await authed_client.post(f"/api/v1/projects/{pid}/runs", json={"outline": "project"})
    finished = await _drive(second.json()["id"], session_factory, file_storage, settings)
    assert finished.status.value == "succeeded", finished.error
    after = await _digests(authed_client, pid)
    assert after[chapter_a["id"]]["summary"] == "My own summary, better."
    assert after[chapter_b["id"]]["runId"] == second.json()["id"]
    # The engine was told it is the person's: it printed theirs and drafted no new one to throw away.
    assert not any("edited by people were kept" in m for m in await _events(authed_client, second.json()["id"]))
    staged = json.loads((Path(settings.runs_dir) / second.json()["id"] / "out" / "digests.json").read_text(encoding="utf-8"))
    assert staged["chapters"]["1"]["summary"] == [{"text": "My own summary, better."}]  # what the run's book printed
    assert staged["chapters"]["1"]["edited"] is True

    # Restoring the run's draft makes it the system's text again.
    restored = await authed_client.post(
        f"/api/v1/projects/{pid}/digests/{chapter_a['id']}/versions/{versions[-1]['id']}/restore",
        json={"expectedContentHash": again.json()["contentHash"]},
    )
    assert restored.status_code == 200, restored.text
    assert (restored.json()["origin"], restored.json()["summary"]) == ("system", "Summary of 1-1. Summary of 1-2.")
    # The run's text again (the statement counts it as the system's), but a person chose it: kept.
    third = await authed_client.post(f"/api/v1/projects/{pid}/runs", json={"outline": "project"})
    finished = await _drive(third.json()["id"], session_factory, file_storage, settings)
    assert finished.status.value == "succeeded", finished.error
    assert (await _digests(authed_client, pid))[chapter_a["id"]]["runId"] == run["id"]

    # The chapter's text changes: the digest says it was drafted from an older text.
    section = next(n for n in outline if n["title"] == "Section A.2")
    patched = await authed_client.patch(f"/api/v1/projects/{pid}/outline/{section['id']}", json={"contentMarkdown": "New text."})
    assert patched.status_code == 200
    assert (await _digests(authed_client, pid))[chapter_a["id"]]["stale"] is True


async def test_digest_terms_are_checked_and_only_chapters_have_one(
    app, authed_client: AsyncClient, session_factory, file_storage, tmp_path: Path,
) -> None:
    settings = _settings(tmp_path)
    app.dependency_overrides[get_settings] = lambda: settings
    pid, chapter_a, chapter_b, _run = await _book(authed_client, session_factory, file_storage, settings)
    outline = (await authed_client.get(f"/api/v1/projects/{pid}/outline")).json()["items"]
    section_a1 = next(n for n in outline if n["title"] == "Section A.1")
    url = f"/api/v1/projects/{pid}/digests"
    current = (await _digests(authed_client, pid))[chapter_b["id"]]["contentHash"]
    elsewhere = await authed_client.put(f"{url}/{chapter_b['id']}", json={
        "summary": "x", "terms": [{"term": "t", "definition": "d", "nodeId": section_a1["id"]}], "expectedContentHash": current,
    })
    assert elsewhere.status_code == 422 and "section of its chapter" in elsewhere.text
    half = await authed_client.put(f"{url}/{chapter_b['id']}", json={
        "summary": "x", "terms": [{"term": "t", "definition": " "}], "expectedContentHash": current,
    })
    assert half.status_code == 422
    not_chapter = await authed_client.put(
        f"{url}/{section_a1['id']}", json={"summary": "x", "terms": [], "expectedContentHash": ""}
    )
    assert not_chapter.status_code == 409 and not_chapter.json()["code"] == "not_a_chapter"
    missing = await authed_client.put(f"{url}/{uuid.uuid4()}", json={"summary": "x", "terms": [], "expectedContentHash": ""})
    assert missing.status_code == 404
    assert (await authed_client.put(f"{url}/{chapter_b['id']}", json={
        "summary": "x", "terms": [], "expectedContentHash": current, "extra": 1})).status_code == 422
    # The precondition is required: a save that never saw the run's draft cannot replace it.
    blind = await authed_client.put(f"{url}/{chapter_b['id']}", json={"summary": "x", "terms": []})
    assert blind.status_code == 422
    as_new = await authed_client.put(f"{url}/{chapter_b['id']}", json={"summary": "x", "terms": [], "expectedContentHash": ""})
    assert as_new.status_code == 409 and as_new.json()["code"] == "content_conflict"


async def test_the_glossary_shows_conflicts_in_book_order_and_collation(
    app, authed_client: AsyncClient, session_factory, file_storage, tmp_path: Path,
) -> None:
    settings = _settings(tmp_path)
    app.dependency_overrides[get_settings] = lambda: settings
    pid, chapter_a, chapter_b, _run = await _book(authed_client, session_factory, file_storage, settings)
    digests = await _digests(authed_client, pid)
    for chapter, definition in ((chapter_a, "Užitek pro příjemce."), (chapter_b, "Cena na trhu.")):
        terms = [{"term": "hodnota", "definition": definition}, {"term": "chování", "definition": "Projev."},
                 {"term": "čas", "definition": "Doba."}]
        saved = await authed_client.put(f"/api/v1/projects/{pid}/digests/{chapter['id']}", json={
            "summary": "s", "terms": terms, "expectedContentHash": digests[chapter["id"]]["contentHash"],
        })
        assert saved.status_code == 200, saved.text
    assert (await authed_client.patch(f"/api/v1/projects/{pid}", json={"language": "cs"})).status_code == 200
    glossary = (await authed_client.get(f"/api/v1/projects/{pid}/glossary")).json()
    assert glossary["language"] == "cs"
    assert [e["term"] for e in glossary["entries"]] == ["čas", "hodnota", "chování"]
    hodnota = glossary["entries"][1]
    assert hodnota["conflict"] is True
    assert [s["chapterIds"] for s in hodnota["senses"]] == [[chapter_a["id"]], [chapter_b["id"]]]
    assert glossary["entries"][0]["conflict"] is False and glossary["entries"][0]["senses"][0]["chapterIds"] == [
        chapter_a["id"], chapter_b["id"]]


async def test_a_digest_run_redrafts_on_request_unless_the_digest_changed_meanwhile(
    app, authed_client: AsyncClient, session_factory, file_storage, tmp_path: Path, seeded_user,
) -> None:
    settings = _settings(tmp_path)
    app.dependency_overrides[get_settings] = lambda: settings
    pid, chapter_a, chapter_b, base = await _book(authed_client, session_factory, file_storage, settings)
    digests = await _digests(authed_client, pid)
    saved = await authed_client.put(f"/api/v1/projects/{pid}/digests/{chapter_a['id']}", json={
        "summary": "Mine.", "terms": [], "expectedContentHash": digests[chapter_a["id"]]["contentHash"],
    })
    assert saved.status_code == 200

    whole = await authed_client.post(f"/api/v1/projects/{pid}/digest-runs", json={})
    assert whole.status_code == 202 and whole.json()["options"]["digestKeys"] == ["2"]  # the edited chapter is left out
    finished = await _drive(whole.json()["id"], session_factory, file_storage, settings)
    assert finished.status.value == "succeeded", finished.error
    assert (await _digests(authed_client, pid))[chapter_a["id"]]["summary"] == "Mine."

    response = await authed_client.post(f"/api/v1/projects/{pid}/digest-runs", json={"nodeId": chapter_a["id"]})
    assert response.status_code == 202, response.text
    queued = response.json()
    assert (queued["kind"], queued["targetNodeId"], queued["options"]["digestKeys"]) == ("digest", chapter_a["id"], ["1"])
    assert queued["startedById"] == str(seeded_user.id)  # whoever starts it pays
    busy = await authed_client.post(f"/api/v1/projects/{pid}/digest-runs", json={})
    assert busy.status_code == 409 and busy.json()["code"] == "check_active"
    check = await authed_client.post(f"/api/v1/projects/{pid}/citation-checks", json={})
    assert check.status_code == 409 and check.json()["code"] == "check_active"  # one light run at a time
    finished = await _drive(queued["id"], session_factory, file_storage, settings)
    assert finished.status.value == "succeeded", finished.error
    after = await _digests(authed_client, pid)
    assert (after[chapter_a["id"]]["origin"], after[chapter_a["id"]]["runId"]) == ("system", queued["id"])
    assert after[chapter_b["id"]]["runId"] == whole.json()["id"]  # only the chapter asked for
    assert any("were replaced by the new draft, as asked" in m for m in await _events(authed_client, queued["id"]))
    versions = (await authed_client.get(f"/api/v1/projects/{pid}/digests/{chapter_a['id']}/versions")).json()["items"]
    assert [v["kind"] for v in versions] == ["run", "edit", "run"] and versions[1]["summary"] == "Mine."
    artifacts = (await authed_client.get(f"/api/v1/runs/{queued['id']}/artifacts")).json()
    assert artifacts["total"] == 0  # nothing to download

    # Edited while the run ran: the draft is not saved over it.
    whole = await authed_client.post(f"/api/v1/projects/{pid}/digest-runs", json={})
    assert whole.status_code == 202 and whole.json()["options"]["digestKeys"] == ["1", "2"], whole.text
    current = (await _digests(authed_client, pid))[chapter_b["id"]]["contentHash"]
    assert (await authed_client.put(f"/api/v1/projects/{pid}/digests/{chapter_b['id']}", json={
        "summary": "Typed while it ran.", "terms": [], "expectedContentHash": current,
    })).status_code == 200
    finished = await _drive(whole.json()["id"], session_factory, file_storage, settings)
    assert finished.status.value == "succeeded", finished.error
    after = await _digests(authed_client, pid)
    assert after[chapter_b["id"]]["summary"] == "Typed while it ran." and after[chapter_a["id"]]["runId"] == whole.json()["id"]
    assert any("changed while they were being drafted" in m for m in await _events(authed_client, whole.json()["id"]))


async def test_digest_runs_need_the_setting_a_chapter_and_text(
    app, authed_client: AsyncClient, session_factory, file_storage, tmp_path: Path,
) -> None:
    settings = _settings(tmp_path)
    app.dependency_overrides[get_settings] = lambda: settings
    pid, chapter_a, _chapter_b, _base = await _book(authed_client, session_factory, file_storage, settings, digests=False)
    assert await _digests(authed_client, pid) == {}  # a run without the setting drafts none
    off = await authed_client.post(f"/api/v1/projects/{pid}/digest-runs", json={})
    assert off.status_code == 409 and off.json()["code"] == "digests_off"
    assert (await authed_client.patch(f"/api/v1/projects/{pid}", json={"chapterDigests": True})).json()["chapterDigests"]
    outline = (await authed_client.get(f"/api/v1/projects/{pid}/outline")).json()["items"]
    section = next(n for n in outline if n["title"] == "Section A.1")
    not_chapter = await authed_client.post(f"/api/v1/projects/{pid}/digest-runs", json={"nodeId": section["id"]})
    assert not_chapter.status_code == 409 and not_chapter.json()["code"] == "not_a_chapter"
    unknown = await authed_client.post(f"/api/v1/projects/{pid}/digest-runs", json={"nodeId": str(uuid.uuid4())})
    assert unknown.status_code == 404


async def test_an_export_prints_the_authors_digests_and_the_statement_counts_them(
    app, authed_client: AsyncClient, session_factory, file_storage, tmp_path: Path,
) -> None:
    settings = _settings(tmp_path)
    app.dependency_overrides[get_settings] = lambda: settings
    pid, chapter_a, chapter_b, base = await _book(authed_client, session_factory, file_storage, settings)
    assert (await authed_client.patch(f"/api/v1/projects/{pid}", json={"aiStatement": True})).status_code == 200
    digests = await _digests(authed_client, pid)
    assert (await authed_client.put(f"/api/v1/projects/{pid}/digests/{chapter_b['id']}", json={
        "summary": "The author's summary of B.", "terms": [], "expectedContentHash": digests[chapter_b["id"]]["contentHash"],
    })).status_code == 200
    export = await authed_client.post(f"/api/v1/runs/{base['id']}/exports", json={"format": "latex"})
    assert export.status_code == 202, export.text
    finished = await _drive(export.json()["id"], session_factory, file_storage, settings)
    assert finished.status.value == "succeeded", finished.error
    out = Path(settings.runs_dir) / base["id"] / "out"
    staged = json.loads((out / "digests.json").read_text(encoding="utf-8"))["chapters"]
    assert staged["2"]["summary"] == [{"text": "The author's summary of B."}] and staged["2"]["source"] == "authors"
    assert staged["1"]["terms"][0]["section"] == "1-1"
    facts = json.loads((Path(settings.runs_dir) / base["id"] / "ai_use.json").read_text(encoding="utf-8"))
    assert (facts["digests"], facts["digests_edited"]) == (2, 1)
    md = next(out.glob("*.md")).read_text(encoding="utf-8")
    assert "The author's summary of B." in md

    # The record shows each chapter digest's origin, and the statement preview counts them.
    provenance = (await authed_client.get(f"/api/v1/projects/{pid}/provenance")).json()
    by_node = {d["nodeId"]: d for d in provenance["digests"]}
    assert by_node[chapter_a["id"]]["origin"] == "system" and by_node[chapter_a["id"]]["drafts"][0]["runId"] == base["id"]
    assert by_node[chapter_b["id"]]["origin"] == "people" and by_node[chapter_b["id"]]["editors"]
    assert (provenance["facts"]["digests"], provenance["facts"]["digestsEdited"]) == (2, 1)
    assert any("klíčové pojmy 2 kapitol; lidé je u 1 z nich upravili" in p for p in provenance["statement"]), provenance["statement"]

    # Switched off: the export leaves them out and the statement does not mention them.
    assert (await authed_client.patch(f"/api/v1/projects/{pid}", json={"chapterDigests": False})).status_code == 200
    export = await authed_client.post(f"/api/v1/runs/{base['id']}/exports", json={"format": "latex"})
    finished = await _drive(export.json()["id"], session_factory, file_storage, settings)
    assert finished.status.value == "succeeded" and export.json()["options"]["digests"] is False
    facts = json.loads((Path(settings.runs_dir) / base["id"] / "ai_use.json").read_text(encoding="utf-8"))
    assert facts["digests"] == 0
    provenance = (await authed_client.get(f"/api/v1/projects/{pid}/provenance")).json()
    assert provenance["facts"]["digests"] == 0 and not any("klíčové pojmy" in p for p in provenance["statement"])


# Every digest route, the capability it needs, and a body the route accepts.
ROUTES = [
    ("get", "/digests", "read", None),
    ("put", "/digests/{chapter}", "edit", {"summary": "s", "terms": [], "expectedContentHash": "x"}),
    ("get", "/digests/{chapter}/versions", "read", None),
    ("post", "/digests/{chapter}/versions/{version}/restore", "edit", {"expectedContentHash": "x"}),
    ("get", "/glossary", "read", None),
    ("post", "/digest-runs", "run", {}),
]
ROLE_MAY = {
    "owner": {"read", "edit", "run"},
    "editor": {"read", "edit", "run"},
    "reviewer": {"read"},
    "reader": {"read"},
}


@pytest.mark.parametrize("role", ["owner", "editor", "reviewer", "reader", "outsider", "nobody"])
async def test_every_digest_route_per_role(
    role: str, app, authed_client: AsyncClient, session_factory, file_storage, tmp_path: Path, client_for,
) -> None:
    settings = _settings(tmp_path)
    app.dependency_overrides[get_settings] = lambda: settings
    pid, chapter_a, _chapter_b, _base = await _book(authed_client, session_factory, file_storage, settings)
    version = (await authed_client.get(f"/api/v1/projects/{pid}/digests/{chapter_a['id']}/versions")).json()["items"][0]
    if role == "owner":
        member = authed_client
    elif role == "nobody":
        member = AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver",
                             headers={"X-Requested-With": "XMLHttpRequest"})
    else:
        member, user = await client_for(f"{role}-digests@example.com")
        if role != "outsider":
            await share(session_factory, pid, user, role)
    for method, path, need, body in ROUTES:
        url = f"/api/v1/projects/{pid}" + path.format(chapter=chapter_a["id"], version=version["id"])
        response = await member.request(method.upper(), url, json=body) if body is not None else await member.request(method.upper(), url)
        where = (role, method, path, response.status_code, response.text[:200])
        if role == "nobody":
            assert response.status_code == 401, where
        elif role == "outsider":
            assert response.status_code == 404 and response.json()["detail"] == f"project {pid} does not exist", where
        elif need in ROLE_MAY[role]:
            assert response.status_code < 400 or response.json().get("code") in {"content_conflict", "check_active"}, where
        else:
            assert (response.status_code, response.json()["code"]) == (403, "role_forbidden"), where


async def test_the_import_keeps_people_s_digests_and_refuses_drafts_of_an_older_text(
    app, authed_client: AsyncClient, session_factory, file_storage, tmp_path: Path,
) -> None:
    from api.application.digests import import_digests

    settings = _settings(tmp_path)
    app.dependency_overrides[get_settings] = lambda: settings
    pid, chapter_a, chapter_b, base = await _book(authed_client, session_factory, file_storage, settings)
    digests = await _digests(authed_client, pid)
    assert (await authed_client.put(f"/api/v1/projects/{pid}/digests/{chapter_a['id']}", json={
        "summary": "Mine.", "terms": [], "expectedContentHash": digests[chapter_a["id"]]["contentHash"],
    })).status_code == 200
    out = Path(settings.runs_dir) / base["id"] / "out"
    data = json.loads((out / "digests.json").read_text(encoding="utf-8"))
    for entry in data["chapters"].values():
        entry.pop("source", None)
    outline = (await authed_client.get(f"/api/v1/projects/{pid}/outline")).json()["items"]
    texts = [n["contentMarkdown"] for n in sorted(outline, key=lambda n: n["sectionNumber"]) if n["sectionNumber"].startswith("1.")]
    data["chapters"]["1"]["basis"] = basis_hash(texts)
    data["chapters"]["2"]["basis"] = "an-older-text"
    (out / "digests.json").write_text(json.dumps(data), encoding="utf-8")
    async with session_factory() as session:
        repo, outline = SqlAlchemyDigestRepository(session), SqlAlchemyOutlineRepository(session)
        result = await import_digests(uuid.UUID(pid), out, outline, repo, run_id=None, author_id=None)
        assert (result.written, result.kept_edited, result.stale_text) == ([], ["1"], ["2"])
        replaced = await import_digests(uuid.UUID(pid), out, outline, repo, run_id=None, author_id=None,
                                        requested={"1": (await _digests(authed_client, pid))[chapter_a["id"]]["contentHash"]},
                                        replace_edited=True)
        assert replaced.replaced_edited == ["1"]
    assert (await _digests(authed_client, pid))[chapter_a["id"]]["origin"] == "system"


async def test_digest_runs_refuse_on_the_legacy_cli_and_before_admission_when_off(
    app, authed_client: AsyncClient, session_factory, file_storage, tmp_path: Path,
) -> None:
    settings = _settings(tmp_path)
    app.dependency_overrides[get_settings] = lambda: settings
    pid, _a, _b, _base = await _book(authed_client, session_factory, file_storage, settings)
    legacy = _settings(tmp_path, cli_entrypoint="main.py")
    app.dependency_overrides[get_settings] = lambda: legacy
    refused = await authed_client.post(f"/api/v1/projects/{pid}/digest-runs", json={})
    assert refused.status_code == 409 and refused.json()["code"] == "digests_unsupported"
    app.dependency_overrides[get_settings] = lambda: settings
    assert (await authed_client.patch(f"/api/v1/projects/{pid}", json={"chapterDigests": False})).status_code == 200
    # Off is said first, whatever else would stop it.
    assert (await authed_client.post(f"/api/v1/projects/{pid}/digest-runs", json={})).json()["code"] == "digests_off"


async def test_a_restore_names_only_versions_of_its_own_chapter(
    app, authed_client: AsyncClient, session_factory, file_storage, tmp_path: Path,
) -> None:
    settings = _settings(tmp_path)
    app.dependency_overrides[get_settings] = lambda: settings
    pid, chapter_a, chapter_b, _base = await _book(authed_client, session_factory, file_storage, settings)
    version_b = (await authed_client.get(f"/api/v1/projects/{pid}/digests/{chapter_b['id']}/versions")).json()["items"][0]
    current = (await _digests(authed_client, pid))[chapter_a["id"]]["contentHash"]
    elsewhere = await authed_client.post(
        f"/api/v1/projects/{pid}/digests/{chapter_a['id']}/versions/{version_b['id']}/restore",
        json={"expectedContentHash": current},
    )
    assert elsewhere.status_code == 404
    version_a = (await authed_client.get(f"/api/v1/projects/{pid}/digests/{chapter_a['id']}/versions")).json()["items"][0]
    stale = await authed_client.post(
        f"/api/v1/projects/{pid}/digests/{chapter_a['id']}/versions/{version_a['id']}/restore",
        json={"expectedContentHash": "not-it"},
    )
    assert stale.status_code == 409 and stale.json()["code"] == "content_conflict"


async def test_new_projects_have_digests_on_and_a_person_turns_them_off(authed_client: AsyncClient) -> None:
    """Issue #484: on by default; an explicit `false` is kept, and a duplicate copies the setting."""
    on = await _create_project(authed_client)
    assert on["chapterDigests"] is True
    off = await _create_project(authed_client, chapterDigests=False)
    assert off["chapterDigests"] is False
    copy = await authed_client.post(f"/api/v1/projects/{off['id']}/duplicate")
    assert copy.status_code == 201, copy.text
    assert copy.json()["chapterDigests"] is False
    # `null` leaves it as it is.
    assert (await authed_client.patch(f"/api/v1/projects/{on['id']}", json={"chapterDigests": None})).json()["chapterDigests"]


async def test_turning_digests_off_keeps_them_and_on_brings_them_back(
    app, authed_client: AsyncClient, session_factory, file_storage, tmp_path: Path,
) -> None:
    settings = _settings(tmp_path)
    app.dependency_overrides[get_settings] = lambda: settings
    pid, chapter_a, chapter_b, base = await _book(authed_client, session_factory, file_storage, settings)
    before = await _digests(authed_client, pid)
    assert set(before) == {chapter_a["id"], chapter_b["id"]}
    assert (await authed_client.patch(f"/api/v1/projects/{pid}", json={"chapterDigests": False})).status_code == 200
    # Off: a full run is not told to draft them and leaves the ones there are as they are.
    run = await authed_client.post(f"/api/v1/projects/{pid}/runs", json={"outline": "project"})
    assert run.json()["options"]["digests"] is False
    finished = await _drive(run.json()["id"], session_factory, file_storage, settings)
    assert finished.status.value == "succeeded", finished.error
    assert await _digests(authed_client, pid) == before
    # On again: the same digests, nothing redrafted by switching.
    assert (await authed_client.patch(f"/api/v1/projects/{pid}", json={"chapterDigests": True})).status_code == 200
    assert await _digests(authed_client, pid) == before


async def test_a_regeneration_drafts_digests_only_once_the_book_has_some(
    app, authed_client: AsyncClient, session_factory, file_storage, tmp_path: Path,
) -> None:
    """Issue #484: a project that had the setting off (every project before 0057) gets its digests
    from its next full run or from Draft; regenerating a section before that drafts none."""
    settings = _settings(tmp_path)
    app.dependency_overrides[get_settings] = lambda: settings
    pid, chapter_a, _chapter_b, _base = await _book(authed_client, session_factory, file_storage, settings, digests=False)
    assert (await authed_client.patch(f"/api/v1/projects/{pid}", json={"chapterDigests": True})).status_code == 200
    outline = (await authed_client.get(f"/api/v1/projects/{pid}/outline")).json()["items"]
    section = next(n for n in outline if n["title"] == "Section A.1")
    regen = await authed_client.post(f"/api/v1/projects/{pid}/outline/{section['id']}/regenerate", json={})
    assert regen.status_code == 202, regen.text
    assert regen.json()["options"]["digests"] is False
    finished = await _drive(regen.json()["id"], session_factory, file_storage, settings)
    assert finished.status.value == "succeeded", finished.error
    assert await _digests(authed_client, pid) == {}

    # Once a full run drafted them, a regeneration keeps its chapter's digest current.
    full = await authed_client.post(f"/api/v1/projects/{pid}/runs", json={"outline": "project"})
    assert full.json()["options"]["digests"] is True
    finished = await _drive(full.json()["id"], session_factory, file_storage, settings)
    assert finished.status.value == "succeeded", finished.error
    assert chapter_a["id"] in await _digests(authed_client, pid)
    regen = await authed_client.post(f"/api/v1/projects/{pid}/outline/{section['id']}/regenerate", json={})
    assert regen.status_code == 202, regen.text
    # Its own chapter's digest only, not every chapter still without one.
    assert (regen.json()["options"]["digests"], regen.json()["options"]["digestKeys"]) == (True, ["1"])
    finished = await _drive(regen.json()["id"], session_factory, file_storage, settings)
    assert finished.status.value == "succeeded", finished.error


async def test_one_drafted_chapter_does_not_make_a_regeneration_draft_the_others(
    app, authed_client: AsyncClient, session_factory, file_storage, tmp_path: Path,
) -> None:
    """Issue #484: a person tries Draft on one chapter, then regenerates a section of another: the
    run is told to draft that chapter's digest only (the engine would otherwise also draft every
    chapter still without one)."""
    settings = _settings(tmp_path)
    app.dependency_overrides[get_settings] = lambda: settings
    pid, chapter_a, chapter_b, _base = await _book(authed_client, session_factory, file_storage, settings, digests=False)
    assert (await authed_client.patch(f"/api/v1/projects/{pid}", json={"chapterDigests": True})).status_code == 200
    draft = await authed_client.post(f"/api/v1/projects/{pid}/digest-runs", json={"nodeId": chapter_b["id"]})
    assert draft.status_code == 202, draft.text
    finished = await _drive(draft.json()["id"], session_factory, file_storage, settings)
    assert finished.status.value == "succeeded", finished.error
    assert set(await _digests(authed_client, pid)) == {chapter_b["id"]}
    outline = (await authed_client.get(f"/api/v1/projects/{pid}/outline")).json()["items"]
    section = next(n for n in outline if n["title"] == "Section A.1")
    regen = await authed_client.post(f"/api/v1/projects/{pid}/outline/{section['id']}/regenerate", json={})
    assert regen.status_code == 202, regen.text
    assert (regen.json()["options"]["digests"], regen.json()["options"]["digestKeys"]) == (True, ["1"])
    finished = await _drive(regen.json()["id"], session_factory, file_storage, settings)
    assert finished.status.value == "succeeded", finished.error
    assert set(await _digests(authed_client, pid)) == {chapter_a["id"], chapter_b["id"]}


async def test_an_export_of_an_older_text_says_nothing_of_digests_there_are_none_of(
    app, authed_client: AsyncClient, session_factory, file_storage, tmp_path: Path,
) -> None:
    """Issue #484: a project that just got the setting, its outline changed since the base run."""
    settings = _settings(tmp_path)
    app.dependency_overrides[get_settings] = lambda: settings
    pid, _a, _b, base = await _book(authed_client, session_factory, file_storage, settings, digests=False)
    assert (await authed_client.patch(f"/api/v1/projects/{pid}", json={"chapterDigests": True})).status_code == 200
    await _create_node(authed_client, pid, "Chapter C")
    export = await authed_client.post(f"/api/v1/runs/{base['id']}/exports", json={"format": "latex"})
    assert export.status_code == 202, export.text
    finished = await _drive(export.json()["id"], session_factory, file_storage, settings)
    assert finished.status.value == "succeeded", finished.error
    messages = await _events(authed_client, export.json()["id"])
    assert any("exported as the base run wrote it" in m for m in messages)
    assert not any("left out of this export" in m for m in messages)
