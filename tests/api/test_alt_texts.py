"""Text alternatives of the figures a book places (issue #459): the list with the sentence that
refers to each picture, a person's word on one (confirm, correct, write, clear), `alt_text` runs
that draft them on the starter's key and never replace a confirmed one unless it was asked for,
exports that carry them, the statement facts, and the access rules of every route."""

from __future__ import annotations

import io
import json
import uuid
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

import figure_fixtures as fx
from api.application.runs import GenerationService
from api.core.settings import get_settings
from api.infrastructure.db.comment_repository import SqlAlchemyCommentRepository
from api.infrastructure.db.figure_repository import SqlAlchemySourceFigureRepository
from api.infrastructure.db.file_repository import SqlAlchemyFileRepository
from api.infrastructure.db.outline_repository import SqlAlchemyOutlineRepository
from api.infrastructure.db.provenance_repository import SqlAlchemyProvenanceRepository
from api.infrastructure.db.repositories import SqlAlchemyProjectRepository
from api.infrastructure.db.run_artifact_repository import SqlAlchemyRunArtifactRepository
from api.infrastructure.db.run_repository import SqlAlchemyRunEventRepository, SqlAlchemyRunRepository
from api.infrastructure.db.source_repository import SqlAlchemySourceRepository
from api.infrastructure.queue.postgres import SqlAlchemyRunQueue
from tests.api.conftest import share
from test_figures import _attach, _row
from test_regenerate_and_export import _create_node, _create_project, _settings

KEY_A, KEY_B = "fig_seeded_page_1_1", "fig_seeded_page_2_1"


async def _drive(run_id: str, session_factory, storage, settings):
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
            figure_repository=SqlAlchemySourceFigureRepository(session),
        )
        return await service.execute(run)


async def _book(client: AsyncClient, session_factory, storage, settings) -> tuple[str, dict]:
    """A project with two figures and a section placing both after a full run, the first referred to."""
    project = await _create_project(client)
    pid = project["id"]
    source = await _attach(client, pid, "report.pdf", b"%PDF-1.7")
    figures = []
    for number, key in enumerate((KEY_A, KEY_B), start=1):
        figure = _row(key, project_id=uuid.UUID(pid), source_id=uuid.UUID(source["id"]), number=number,
                      storage_key=f"figures/{key}.png", thumb_storage_key=f"figures/{key}.thumb.jpg")
        await storage.put(figure.storage_key, io.BytesIO(fx.logo_png()), "image/png")
        figures.append(figure)
    async with session_factory() as session:
        await SqlAlchemySourceFigureRepository(session).save_many(figures)
    node = await _create_node(client, pid, "Blueprints")
    response = await client.post(f"/api/v1/projects/{pid}/runs", json={"outline": "project"})
    assert response.status_code == 202, response.text
    finished = await _drive(response.json()["id"], session_factory, storage, settings)
    assert finished.status.value == "succeeded", finished.error
    text = (
        "Services are designed before they are run. A blueprint [fig:%s] separates the front stage from"
        " the back stage. It is drawn in lanes.\n\n![The lanes of a blueprint](fig:%s)\n\n"
        "![A second picture](fig:%s)\n" % (KEY_A, KEY_A, KEY_B)
    )
    patched = await client.patch(f"/api/v1/projects/{pid}/outline/{node['id']}", json={"contentMarkdown": text})
    assert patched.status_code == 200, patched.text
    return pid, node


async def _placed(client: AsyncClient, pid: str) -> dict:
    response = await client.get(f"/api/v1/projects/{pid}/figures/placed")
    assert response.status_code == 200, response.text
    return response.json()


@pytest.fixture
def vision(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AUTOGENBOOK_VISION_MODEL", "fake-vision")


async def test_placed_figures_carry_the_referring_sentence_and_a_person_confirms_or_corrects(
    app, authed_client: AsyncClient, session_factory, file_storage, tmp_path: Path,
) -> None:
    settings = _settings(tmp_path)
    app.dependency_overrides[get_settings] = lambda: settings
    pid, node = await _book(authed_client, session_factory, file_storage, settings)
    body = await _placed(authed_client, pid)
    assert [i["key"] for i in body["items"]] == [KEY_A, KEY_B] and body["unconfirmed"] == 2
    first = body["items"][0]
    assert first["sentence"] == "A blueprint (▣) separates the front stage from the back stage."
    assert (first["caption"], first["nodeId"], first["altState"], first["altText"]) == (
        "The lanes of a blueprint", node["id"], "none", None,
    )
    url = f"/api/v1/projects/{pid}/figures/{KEY_A}/alt"
    written = await authed_client.put(url, json={"altText": "  Two lanes,\n split by a line. "})
    assert written.status_code == 200, written.text
    assert (written.json()["altText"], written.json()["altState"], written.json()["altDrafted"]) == (
        "Two lanes, split by a line.", "confirmed", False,
    )
    cleared = await authed_client.put(url, json={"altText": ""})
    assert (cleared.json()["altText"], cleared.json()["altState"]) == (None, "none")
    assert (await authed_client.put(url, json={"altText": "x" * 601})).status_code == 422
    missing = await authed_client.put(f"/api/v1/projects/{pid}/figures/fig_not_placed/alt", json={"altText": "x"})
    assert missing.status_code == 404


async def test_an_alt_text_run_drafts_keeps_confirmed_ones_and_exports_print_them(
    app, authed_client: AsyncClient, session_factory, file_storage, tmp_path: Path, vision,
) -> None:
    settings = _settings(tmp_path)
    app.dependency_overrides[get_settings] = lambda: settings
    pid, _node = await _book(authed_client, session_factory, file_storage, settings)
    started = await authed_client.post(f"/api/v1/projects/{pid}/alt-text-runs", json={})
    assert started.status_code == 202, started.text
    run = started.json()
    assert (run["kind"], run["options"]["figureKeys"]) == ("alt_text", [KEY_A, KEY_B])
    finished = await _drive(run["id"], session_factory, file_storage, settings)
    assert finished.status.value == "succeeded", finished.error
    items = {i["key"]: i for i in (await _placed(authed_client, pid))["items"]}
    assert {k: (i["altState"], i["altDrafted"]) for k, i in items.items()} == {
        KEY_A: ("drafted", True), KEY_B: ("drafted", True),
    }
    assert items[KEY_A]["altText"] == f"Three boxes in a row for {KEY_A}."
    # The author confirms A's draft as it is: still the system's text, now confirmed.
    confirmed = await authed_client.put(
        f"/api/v1/projects/{pid}/figures/{KEY_A}/alt", json={"altText": items[KEY_A]["altText"], "confirmed": True},
    )
    assert (confirmed.json()["altState"], confirmed.json()["altDrafted"]) == ("confirmed", True)
    assert (await _placed(authed_client, pid))["unconfirmed"] == 1
    facts = (await authed_client.get(f"/api/v1/projects/{pid}/provenance")).json()["facts"]
    assert (facts["alts"], facts["altsConfirmed"]) == (2, 1)
    # A second whole-book draft leaves the confirmed one out; asking for it by name redrafts it.
    again = await authed_client.post(f"/api/v1/projects/{pid}/alt-text-runs", json={})
    assert again.json()["options"]["figureKeys"] == [KEY_B]
    await _drive(again.json()["id"], session_factory, file_storage, settings)
    assert (await _placed(authed_client, pid))["items"][0]["altState"] == "confirmed"
    asked = await authed_client.post(f"/api/v1/projects/{pid}/alt-text-runs", json={"figureKeys": [KEY_A]})
    await _drive(asked.json()["id"], session_factory, file_storage, settings)
    assert (await _placed(authed_client, pid))["items"][0]["altState"] == "drafted"
    nope = await authed_client.post(f"/api/v1/projects/{pid}/alt-text-runs", json={"figureKeys": ["fig_nope"]})
    assert nope.status_code == 404
    # An export writes the current ones where the engine prints them from, marked as the authors'.
    base = (await authed_client.get(f"/api/v1/projects/{pid}")).json()["lastRunId"]
    export = await authed_client.post(f"/api/v1/runs/{base}/exports", json={"format": "latex"})
    assert export.status_code == 202, export.text
    done = await _drive(export.json()["id"], session_factory, file_storage, settings)
    assert done.status.value == "succeeded", done.error
    staged_path = Path(done.work_dir) / "out" / "figure_alts.json"
    staged = json.loads(staged_path.read_text(encoding="utf-8"))
    assert {k: (v["state"], v["source"]) for k, v in staged["figures"].items()} == {
        KEY_A: ("drafted", "authors"), KEY_B: ("drafted", "authors"),
    }


async def test_alt_text_runs_refuse_without_a_vision_model_or_on_the_legacy_cli(
    app, authed_client: AsyncClient, session_factory, file_storage, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = _settings(tmp_path)
    app.dependency_overrides[get_settings] = lambda: settings
    pid, _node = await _book(authed_client, session_factory, file_storage, settings)
    monkeypatch.delenv("AUTOGENBOOK_VISION_MODEL", raising=False)
    off = await authed_client.post(f"/api/v1/projects/{pid}/alt-text-runs", json={})
    assert off.status_code == 409 and off.json()["code"] == "vision_unavailable"
    monkeypatch.setenv("AUTOGENBOOK_VISION_MODEL", "fake-vision")
    app.dependency_overrides[get_settings] = lambda: _settings(tmp_path, cli_entrypoint="main.py")
    legacy = await authed_client.post(f"/api/v1/projects/{pid}/alt-text-runs", json={})
    assert legacy.status_code == 409 and legacy.json()["code"] == "alt_texts_unsupported"


ROUTES = [
    ("get", "/figures/placed", "read", None),
    ("put", f"/figures/{KEY_A}/alt", "edit", {"altText": "A line.", "confirmed": True}),
    ("post", "/alt-text-runs", "run", {"figureKeys": [KEY_A]}),
]
ROLE_MAY = {"owner": {"read", "edit", "run"}, "editor": {"read", "edit", "run"}, "reviewer": {"read"}, "reader": {"read"}}


@pytest.mark.parametrize("role", ["owner", "editor", "reviewer", "reader", "outsider", "nobody"])
async def test_every_alt_text_route_per_role(
    role: str, app, authed_client: AsyncClient, session_factory, file_storage, tmp_path: Path, client_for, vision,
    seeded_user,
) -> None:
    settings = _settings(tmp_path)
    app.dependency_overrides[get_settings] = lambda: settings
    pid, _node = await _book(authed_client, session_factory, file_storage, settings)
    if role == "owner":
        member, user = authed_client, seeded_user
    elif role == "nobody":
        member, user = AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver",
                                   headers={"X-Requested-With": "XMLHttpRequest"}), None
    else:
        member, user = await client_for(f"{role}-alts@example.com")
        if role != "outsider":
            await share(session_factory, pid, user, role)
    for method, path, need, body in ROUTES:
        url = f"/api/v1/projects/{pid}{path}"
        if body is not None:
            response = await member.request(method.upper(), url, json=body)
        else:
            response = await member.request(method.upper(), url)
        where = (role, method, path, response.status_code, response.text[:200])
        if role == "nobody":
            assert response.status_code == 401, where
        elif role == "outsider":
            assert response.status_code == 404 and response.json()["detail"] == f"project {pid} does not exist", where
        elif need in ROLE_MAY[role]:
            assert response.status_code < 400, where
            if need == "run":  # whoever starts it pays: the run is theirs
                assert response.json()["startedById"] == str(user.id), where
        else:
            assert (response.status_code, response.json()["code"]) == (403, "role_forbidden"), where


async def test_a_person_s_word_during_a_run_stands_and_put_without_text_confirms_the_draft(
    app, authed_client: AsyncClient, session_factory, file_storage, tmp_path: Path, vision,
) -> None:
    settings = _settings(tmp_path)
    app.dependency_overrides[get_settings] = lambda: settings
    pid, _node = await _book(authed_client, session_factory, file_storage, settings)
    first = await authed_client.post(f"/api/v1/projects/{pid}/alt-text-runs", json={})
    await _drive(first.json()["id"], session_factory, file_storage, settings)
    url = f"/api/v1/projects/{pid}/figures/{KEY_B}/alt"
    # `{"confirmed": true}` confirms the draft as it is; it is still counted as the system's.
    confirmed = await authed_client.put(url, json={"confirmed": True})
    assert (confirmed.json()["altText"], confirmed.json()["altState"], confirmed.json()["altDrafted"]) == (
        f"Three boxes in a row for {KEY_B}.", "confirmed", True,
    )
    # Saving the same words again records nothing.
    again = await authed_client.put(url, json={"altText": confirmed.json()["altText"]})
    assert again.json()["altAt"] == confirmed.json()["altAt"]
    # Asked for by name, then corrected while the run is queued: the correction stands.
    asked = await authed_client.post(f"/api/v1/projects/{pid}/alt-text-runs", json={"figureKeys": [KEY_A]})
    await authed_client.put(f"/api/v1/projects/{pid}/figures/{KEY_A}/alt", json={"altText": "Mine, meanwhile."})
    await _drive(asked.json()["id"], session_factory, file_storage, settings)
    items = {i["key"]: i for i in (await _placed(authed_client, pid))["items"]}
    assert (items[KEY_A]["altText"], items[KEY_A]["altState"]) == ("Mine, meanwhile.", "confirmed")
    events = [e["message"] for e in (await authed_client.get(f"/api/v1/runs/{asked.json()['id']}/events?limit=500")).json()["items"]]
    assert any("confirmed or changed were kept" in m for m in events)


async def test_excluded_figures_are_left_out_and_a_failed_run_leaves_no_drafts_to_print(
    app, authed_client: AsyncClient, session_factory, file_storage, tmp_path: Path, vision, monkeypatch,
) -> None:
    settings = _settings(tmp_path)
    app.dependency_overrides[get_settings] = lambda: settings
    pid, _node = await _book(authed_client, session_factory, file_storage, settings)
    async with session_factory() as session:
        repo = SqlAlchemySourceFigureRepository(session)
        figure = await repo.get_by_key(uuid.UUID(pid), KEY_B)
        await repo.update_user_fields(figure.id, {"user_excluded": True}, figure.updated_at)
    body = await _placed(authed_client, pid)
    assert [i["key"] for i in body["items"]] == [KEY_A] and body["unconfirmed"] == 1
    from api.infrastructure.cli import book_command

    monkeypatch.setenv("FAKE_CLI_FAIL_ERROR", "the vision endpoint went away")
    monkeypatch.setattr(book_command, "ENV_ALLOWLIST", book_command.ENV_ALLOWLIST + ("FAKE_CLI_FAIL_ERROR",))
    started = await authed_client.post(f"/api/v1/projects/{pid}/alt-text-runs", json={})
    assert started.json()["options"]["figureKeys"] == [KEY_A]
    finished = await _drive(started.json()["id"], session_factory, file_storage, settings)
    assert finished.status.value == "failed"
    staged = json.loads((Path(finished.work_dir) / "out" / "figure_alts.json").read_text(encoding="utf-8"))
    assert staged["figures"] == {}  # what the engine saved before it stopped is not the authors'


def test_the_referring_sentence_is_the_figure_s_own() -> None:
    from api.application.alt_texts import _referring_sentence

    text = "Intro. See [fig:fig_a_10] here. Then e.g. a [fig:fig_a_1] shows lanes [kb_x_1]. End."
    assert _referring_sentence(text, "fig_a_1") == "Then e.g. a (▣) shows lanes."
    assert _referring_sentence("![Inline](fig:fig_y) only.", "fig_y") == ""
    assert _referring_sentence("Write `[fig:fig_x]` to refer. The blueprint [fig:fig_x] has lanes.", "fig_x") == (
        "The blueprint (▣) has lanes."
    )
    assert _referring_sentence("Intro. See Fig. 2 in [fig:fig_x] now.", "fig_x") == "See Fig. 2 in (▣) now."
    assert _referring_sentence("As shown ([fig:fig_x]), it works.", "fig_x") == "As shown (▣), it works."


def test_the_basis_is_the_same_in_any_session_time_zone() -> None:
    from dataclasses import replace
    from datetime import datetime, timedelta, timezone as tz

    from api.application.alt_texts import alt_basis

    utc = _row("fig_k", alt_text="A.", alt_state="drafted", alt_at=datetime(2026, 12, 27, 6, 0, tzinfo=tz.utc))
    prague = replace(utc, alt_at=utc.alt_at.astimezone(tz(timedelta(hours=1))))
    assert alt_basis(utc) == alt_basis(prague)


async def test_re_mining_keeps_the_text_and_a_new_picture_needs_a_new_look(
    app, authed_client: AsyncClient, session_factory, file_storage, tmp_path: Path,
) -> None:
    from dataclasses import replace

    settings = _settings(tmp_path)
    app.dependency_overrides[get_settings] = lambda: settings
    pid, _node = await _book(authed_client, session_factory, file_storage, settings)
    await authed_client.put(f"/api/v1/projects/{pid}/figures/{KEY_A}/alt", json={"altText": "Lanes.", "confirmed": True})
    await authed_client.put(f"/api/v1/projects/{pid}/figures/{KEY_B}/alt", json={"altText": "Boxes.", "confirmed": True})
    async with session_factory() as session:
        repo = SqlAlchemySourceFigureRepository(session)
        a = await repo.get_by_key(uuid.UUID(pid), KEY_A)
        b = await repo.get_by_key(uuid.UUID(pid), KEY_B)
        # The miner's rows carry no alt text: the same picture again, and a new picture for B.
        await repo.save_many([
            replace(a, alt_text=None, alt_state="none"),
            replace(b, alt_text=None, alt_state="none", sha256="b" * 64),
        ])
    items = {i["key"]: i for i in (await _placed(authed_client, pid))["items"]}
    assert (items[KEY_A]["altText"], items[KEY_A]["altState"]) == ("Lanes.", "confirmed")
    assert (items[KEY_B]["altText"], items[KEY_B]["altState"]) == ("Boxes.", "drafted")


async def test_a_reader_gets_a_text_alternative_only_once_confirmed(
    app, authed_client: AsyncClient, session_factory, file_storage, tmp_path: Path, client_for,
) -> None:
    settings = _settings(tmp_path)
    app.dependency_overrides[get_settings] = lambda: settings
    pid, _node = await _book(authed_client, session_factory, file_storage, settings)
    async with session_factory() as session:
        repo = SqlAlchemySourceFigureRepository(session)
        a = await repo.get_by_key(uuid.UUID(pid), KEY_A)
        await repo.update_user_fields(a.id, {"alt_text": "A draft.", "alt_state": "drafted", "alt_drafted": True}, a.updated_at)
    await authed_client.put(f"/api/v1/projects/{pid}/figures/{KEY_B}/alt", json={"altText": "Checked.", "confirmed": True})
    reader, user = await client_for("reader-alt-rule@example.com")
    await share(session_factory, pid, user, "reader")
    items = {i["key"]: i for i in (await _placed(reader, pid))["items"]}
    assert (items[KEY_A]["altText"], items[KEY_A]["altState"]) == (None, "drafted")
    assert items[KEY_B]["altText"] == "Checked."
    owner = {i["key"]: i for i in (await _placed(authed_client, pid))["items"]}
    assert owner[KEY_A]["altText"] == "A draft."
    figures = (await reader.get(f"/api/v1/projects/{pid}/figures")).json()
    listed = {f["key"]: f for f in (figures["items"] if isinstance(figures, dict) else figures)}
    assert listed[KEY_A]["altText"] is None and listed[KEY_B]["altText"] == "Checked."


async def test_a_figure_of_a_source_attached_after_the_last_full_run_is_exported_and_drafted(
    app, authed_client: AsyncClient, session_factory, file_storage, tmp_path: Path, vision,
) -> None:
    """Issue #466: the export and the drafting run reuse the full run's work directory; the source
    attached since is staged there (its file and its figures' sidecar) for both, so the figure the
    editor shows is printed and drafted without a new full run."""
    settings = _settings(tmp_path)
    app.dependency_overrides[get_settings] = lambda: settings
    project = await _create_project(authed_client)
    pid = project["id"]
    node = await _create_node(authed_client, pid, "Blueprints")
    response = await authed_client.post(f"/api/v1/projects/{pid}/runs", json={"outline": "project"})
    base = await _drive(response.json()["id"], session_factory, file_storage, settings)
    assert base.status.value == "succeeded", base.error

    source = await _attach(authed_client, pid, "late.pdf", b"%PDF-1.7 late")
    figure = _row("fig_late_page_1_1", project_id=uuid.UUID(pid), source_id=uuid.UUID(source["id"]),
                  storage_key="figures/late.png", thumb_storage_key="figures/late.thumb.jpg")
    await file_storage.put(figure.storage_key, io.BytesIO(fx.logo_png()), "image/png")
    async with session_factory() as session:
        await SqlAlchemySourceFigureRepository(session).save_many([figure])
    text = "A late chart [fig:fig_late_page_1_1] rises.\n\n![A late chart](fig:fig_late_page_1_1)\n"
    patched = await authed_client.patch(f"/api/v1/projects/{pid}/outline/{node['id']}", json={"contentMarkdown": text})
    assert patched.status_code == 200, patched.text

    export = await authed_client.post(f"/api/v1/runs/{base.id}/exports", json={"format": "latex"})
    assert export.status_code == 202, export.text
    done = await _drive(export.json()["id"], session_factory, file_storage, settings)
    assert done.status.value == "succeeded", done.error
    staged = Path(done.work_dir) / "kb" / source["id"]
    assert (staged / "late.pdf").read_bytes() == b"%PDF-1.7 late"
    manifest = json.loads((staged / ".figures" / "figures.json").read_text(encoding="utf-8"))
    assert [f["id"] for f in manifest["figures"]] == ["fig_late_page_1_1"]
    [markdown] = [p for p in (Path(done.work_dir) / "out").glob("*.md")]
    assert "](figures/fig_late_page_1_1.png)" in markdown.read_text(encoding="utf-8")

    # A file cut off on its way is fetched again, never kept as it is.
    (staged / "late.pdf").write_bytes(b"%PDF")
    started = await authed_client.post(f"/api/v1/projects/{pid}/alt-text-runs", json={})
    assert started.status_code == 202, started.text
    drafted = await _drive(started.json()["id"], session_factory, file_storage, settings)
    assert drafted.status.value == "succeeded", drafted.error
    assert (staged / "late.pdf").read_bytes() == b"%PDF-1.7 late"
    assert not list(staged.glob("*.part"))
    [item] = (await _placed(authed_client, pid))["items"]
    assert (item["key"], item["altState"]) == ("fig_late_page_1_1", "drafted")
