"""Figures mined from sources (issue #187): the `figures` source job (real
engine miner on a generated PDF, and a stub engine for its failure paths),
the merge that keeps user edits across re-mining, the endpoints, image
sources, and the sidecar a run gets."""

from __future__ import annotations

import asyncio
import io
import json
import os
import stat
import sys
import uuid
from dataclasses import replace
from functools import partial
from types import SimpleNamespace
from datetime import datetime, timedelta, timezone
from pathlib import Path, PurePosixPath
from typing import Any

import pytest
import pytest_asyncio
from httpx import AsyncClient
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.api.conftest import add_migration_account
from api.application.figure_job import FiguresJob, thumbnail_jpeg
from api.application.figures import USER_EXCLUDED, merge_mined, stage_figures
from api.application.graph_import import _sync_source_chunk_counts
from api.application.runs import GenerationService
from api.application.source_jobs import SourceJobContext, SourceJobRegistry, SourceJobRunner
from api.core.secrets import LlmKeyCipher
from api.core.settings import Settings, get_settings
from api.domain.models import ArtifactKind, Project, SourceFigure, SourceStatus
from api.infrastructure.cli.artifacts import collect_artifact_paths
from api.infrastructure.cli.book_command import engine_env
from api.infrastructure.db.figure_repository import SqlAlchemySourceFigureRepository
from api.infrastructure.db.file_repository import SqlAlchemyFileRepository
from api.infrastructure.db.models import SourceJobRecord, UserRecord
from api.infrastructure.db.source_repository import SqlAlchemySourceRepository
from api.infrastructure.storage.memory import InMemoryFileStorage

from engine.figures.kb import _sidecar
from engine.figures.mine import MINER_VERSION, SourceFigures
from engine.figures.types import FigureRecord

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "tests" / "engine"))
import figure_fixtures as fx  # noqa: E402

PROJECT = {"title": "Services", "subtitle": "S", "authors": ["Ada"], "topic": "service science"}


@pytest_asyncio.fixture
async def session_factory(isolated_session_factory):
    """Own connection per session: the runner heartbeats next to the handler."""
    yield isolated_session_factory


@pytest.fixture(scope="module")
def report_pdf(tmp_path_factory: pytest.TempPathFactory) -> bytes:
    return fx.make_pdf(tmp_path_factory.mktemp("pdf") / "report.pdf").read_bytes()


def _settings(tmp_path: Path, **overrides: Any) -> Settings:
    values = {
        "cli_python": sys.executable,
        "repo_root": str(REPO_ROOT),
        "kb_extract_cache_dir": str(tmp_path / "cache"),
        **overrides,
    }
    return get_settings().model_copy(update=values)


async def _project(client: AsyncClient) -> str:
    response = await client.post("/api/v1/projects", json=PROJECT)
    assert response.status_code == 201, response.text
    return response.json()["id"]


async def _attach(client: AsyncClient, project_id: str, filename: str, content: bytes) -> dict:
    upload = await client.post(
        "/api/v1/files", files={"file": (filename, content, "application/octet-stream")}
    )
    assert upload.status_code == 201, upload.text
    response = await client.post(
        f"/api/v1/projects/{project_id}/sources", json={"fileId": upload.json()["id"]}
    )
    assert response.status_code == 201, response.text
    return response.json()


async def _run_job(session_factory, storage, settings: Settings) -> SourceJobRecord:
    # Only the `figures` kind: the bibliography job queued next to it has its own tests.
    runner = SourceJobRunner(session_factory, storage, settings, SourceJobRegistry([FiguresJob()]), "worker-1")
    assert await runner.run_next(asyncio.Event())
    async with session_factory() as session:
        return (await session.scalars(select(SourceJobRecord).order_by(SourceJobRecord.updated_at.desc()))).first()


# --------------------------------------------------------------------------
# The job with the real miner, then the endpoints
# --------------------------------------------------------------------------


async def test_figures_are_mined_at_upload_and_edited_by_users(
    authed_client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    file_storage: InMemoryFileStorage,
    report_pdf: bytes,
    tmp_path: Path,
) -> None:
    project_id = await _project(authed_client)
    source = await _attach(authed_client, project_id, "report.pdf", report_pdf)
    assert "figures" in [job["kind"] for job in source["jobs"]]
    assert (source["figuresCount"], source["ownWork"]) == (0, False)

    job = await _run_job(session_factory, file_storage, _settings(tmp_path))
    assert job.status == "succeeded", job.error
    assert job.result == {"figures": job.result["figures"], "kept": 2}

    base = f"/api/v1/projects/{project_id}/sources/{source['id']}"
    figures = (await authed_client.get(f"{base}/figures")).json()
    kept = [f for f in figures if not f["excluded"]]
    assert [f["label"] for f in kept] == ["Figure 1", "Figure 2"]
    # The ids a run uses: the source staged at kb/<source uuid>/<file name>.
    assert all(f["key"].startswith("fig_" + source["id"].replace("-", "_")) for f in figures)
    chart = kept[0]
    assert chart["caption"] == chart["originalCaption"] == "Growth of service employment, 1950-2020."
    assert {f["excludeReason"] for f in figures if f["excluded"]} <= {"repeated", "duplicate", "blank", "decorative", "small"}
    assert (await authed_client.get(base)).json()["figuresCount"] == 2

    # Images: full size and thumbnail, from object storage.
    image = await authed_client.get(f"/api/v1/projects/{project_id}/figures/{chart['key']}/image")
    assert image.status_code == 200
    assert image.headers["content-type"] == "image/png"
    assert image.headers["x-content-type-options"] == "nosniff"
    assert image.headers["cache-control"].startswith("private")
    thumb = await authed_client.get(
        f"/api/v1/projects/{project_id}/figures/{chart['key']}/image", params={"size": "thumb"}
    )
    assert thumb.headers["content-type"] == "image/jpeg"
    from PIL import Image

    assert max(Image.open(io.BytesIO(thumb.content)).size) <= 320

    # User edits: a caption of their own, one figure set aside.
    patched = await authed_client.patch(
        f"{base}/figures/{chart['id']}", json={"caption": "  Service employment  "}
    )
    assert patched.status_code == 200, patched.text
    assert (patched.json()["caption"], patched.json()["originalCaption"]) == (
        "Service employment", chart["originalCaption"],
    )
    photo = kept[1]
    excluded = (await authed_client.patch(f"{base}/figures/{photo['id']}", json={"excluded": True})).json()
    assert (excluded["excluded"], excluded["excludeReason"]) == (True, USER_EXCLUDED)
    assert (await authed_client.get(base)).json()["figuresCount"] == 1

    # Project-wide search over kept figures.
    found = (await authed_client.get(f"/api/v1/projects/{project_id}/figures", params={"q": "service EMPLOY"})).json()
    assert [f["key"] for f in found["items"]] == [chart["key"]] and found["total"] == 1
    assert (await authed_client.get(f"/api/v1/projects/{project_id}/figures", params={"q": "nothing-like-this"})).json()["total"] == 0

    # Mining again keeps the user's edits per figure.
    again = await authed_client.post(f"{base}/jobs", json={"kind": "figures"})
    assert again.status_code == 202, again.text
    job = await _run_job(session_factory, file_storage, _settings(tmp_path))
    assert job.status == "succeeded", job.error
    by_key = {f["key"]: f for f in (await authed_client.get(f"{base}/figures")).json()}
    assert by_key[chart["key"]]["caption"] == "Service employment"
    assert by_key[photo["key"]]["excludeReason"] == USER_EXCLUDED
    assert len(by_key) == len(figures)

    # A blank caption restores the source's own; bringing a figure back.
    restored = (await authed_client.patch(f"{base}/figures/{chart['id']}", json={"caption": ""})).json()
    assert restored["caption"] == chart["originalCaption"]
    back = (await authed_client.patch(f"{base}/figures/{photo['id']}", json={"excluded": False})).json()
    assert (back["excluded"], back["excludeReason"]) == (False, None)

    # A run's sidecar is what the engine accepts for the file it stages.
    own = await authed_client.patch(base, json={"ownWork": True})
    assert own.json()["ownWork"] is True
    run = SimpleNamespace(project_id=uuid.UUID(project_id), id=uuid.uuid4(), work_dir=str(tmp_path))
    async with session_factory() as session:
        service = SimpleNamespace(
            _sources=SqlAlchemySourceRepository(session),
            _files=SqlAlchemyFileRepository(session),
            _figures=SqlAlchemySourceFigureRepository(session),
            _storage=file_storage,
        )
        service._write_source_sync = partial(GenerationService._write_source_sync, service)
        await GenerationService._download_sources(service, run)  # type: ignore[arg-type]
        rows = await SqlAlchemySourceFigureRepository(session).list_for_sources([uuid.UUID(source["id"])])
    kb = tmp_path / "kb"
    source_dir = kb / source["id"]
    assert (source_dir / "report.pdf").read_bytes() == report_pdf
    staged = _sidecar(source_dir / "report.pdf", kb)
    assert staged is not None and staged.own_work
    assert {r.id for r in staged.figures} == set(by_key)
    staged_kept = [r for r in staged.figures if not r.excluded]
    assert [r.caption for r in staged_kept] == [chart["originalCaption"], photo["caption"]]
    assert all((staged.directory / r.asset).is_file() for r in staged_kept)
    manifest = json.loads((source_dir / ".figures" / "figures.json").read_text())
    assert manifest["miner"] == MINER_VERSION

    # Staged again over it (issue #466): mined by another miner version (ids may differ), or with
    # images that cannot be fetched, the sidecar there stays as it was, its pictures with it.
    before = (source_dir / ".figures" / "figures.json").read_text()
    stale = [replace(row, miner="figures-v0") for row in rows[uuid.UUID(source["id"])]]
    await stage_figures(source_dir, stale, own_work=False, storage=file_storage)
    broken = [replace(rows[uuid.UUID(source["id"])][0], storage_key="figures/missing.png", user_excluded=False)]
    await stage_figures(source_dir, broken, own_work=False, storage=file_storage)
    assert (source_dir / ".figures" / "figures.json").read_text() == before
    assert all((staged.directory / r.asset).is_file() for r in staged_kept)
    assert not (source_dir / ".figures.new").exists()
    # Staged anew where there is none: no sidecar, the engine mines the source.
    fresh_dir = tmp_path / "fresh"
    fresh_dir.mkdir()
    await stage_figures(fresh_dir, broken, own_work=False, storage=file_storage)
    await stage_figures(fresh_dir, stale, own_work=False, storage=file_storage)
    assert not (fresh_dir / ".figures").exists() and not (fresh_dir / ".figures.new").exists()
    # An image already staged under its name is copied, not fetched again; an exclusion applies.
    class NoFetch:
        async def open(self, key: str):  # noqa: ANN202
            raise AssertionError(f"fetched {key} again")

    kept_rows = rows[uuid.UUID(source["id"])]
    excluded = [replace(kept_rows[0], user_excluded=True), *kept_rows[1:]]
    await stage_figures(source_dir, excluded, own_work=False, storage=NoFetch())  # type: ignore[arg-type]
    again = _sidecar(source_dir / "report.pdf", kb)
    assert again is not None and next(r for r in again.figures if r.id == kept_rows[0].figure_key).excluded

    # A source that is gone takes its figures along.
    assert (await authed_client.delete(base)).status_code == 204
    gone = await authed_client.get(f"/api/v1/projects/{project_id}/figures/{chart['key']}/image")
    assert gone.status_code == 404


async def test_figure_routes_404_for_unknown_ids(authed_client: AsyncClient) -> None:
    project_id = await _project(authed_client)
    missing = uuid.uuid4()
    assert (await authed_client.get(f"/api/v1/projects/{project_id}/sources/{missing}/figures")).status_code == 404
    assert (await authed_client.get(f"/api/v1/projects/{missing}/figures")).status_code == 404
    image = await authed_client.get(f"/api/v1/projects/{project_id}/figures/fig_nope_page_1_1/image")
    assert image.status_code == 404
    bad_key = await authed_client.get(f"/api/v1/projects/{project_id}/figures/..%2Fetc/image")
    assert bad_key.status_code in (404, 422)


async def test_figures_require_a_login(client: AsyncClient) -> None:
    response = await client.get(f"/api/v1/projects/{uuid.uuid4()}/figures")
    assert response.status_code == 401


# --------------------------------------------------------------------------
# Image sources
# --------------------------------------------------------------------------


async def test_an_image_is_a_source_with_one_figure(
    authed_client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    file_storage: InMemoryFileStorage,
    tmp_path: Path,
) -> None:
    project_id = await _project(authed_client)
    source = await _attach(authed_client, project_id, "service-blueprint.png", fx.photo_png())
    assert source["type"] == "image"
    job = await _run_job(session_factory, file_storage, _settings(tmp_path))
    assert job.status == "succeeded", job.error
    [figure] = (await authed_client.get(f"/api/v1/projects/{project_id}/sources/{source['id']}/figures")).json()
    assert (figure["locator"], figure["caption"]) == ("image", "Service blueprint")


async def test_figures_left_undescribed_for_want_of_a_key_say_so(
    authed_client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    file_storage: InMemoryFileStorage,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Issue #481: under `required`, an uploader without a key gets figures, no descriptions (no
    deployment key), and the source's job says why."""
    monkeypatch.setenv("AUTOGENBOOK_VISION_MODEL", "vision-model")
    project_id = await _project(authed_client)
    source = await _attach(authed_client, project_id, "service-blueprint.png", fx.photo_png())
    settings = _settings(tmp_path, llm_key_encryption_key="a" * 43 + "=", llm_key_policy="required")
    job = await _run_job(session_factory, file_storage, settings)
    assert job.status == "succeeded", job.error
    assert (job.result["figures"], job.result["reason"]) == (1, "no_llm_key")
    listed = (await authed_client.get(f"/api/v1/projects/{project_id}/sources/{source['id']}")).json()
    [figures_job] = [j for j in listed["jobs"] if j["kind"] == "figures"]
    assert figures_job["reason"] == "no_llm_key" and "no usable LLM API key" in figures_job["note"]
    [figure] = (await authed_client.get(f"/api/v1/projects/{project_id}/sources/{source['id']}/figures")).json()
    assert figure["description"] == ""


async def test_image_sources_are_not_errors_for_having_no_chunks(
    session_factory: async_sessionmaker[AsyncSession], authed_client: AsyncClient
) -> None:
    project_id = await _project(authed_client)
    picture = await _attach(authed_client, project_id, "diagram.png", fx.logo_png())
    text = await _attach(authed_client, project_id, "notes.txt", b"plain text")
    async with session_factory() as session:
        repository = SqlAlchemySourceRepository(session)
        project = Project.__new__(Project)
        project.id = uuid.UUID(project_id)
        await _sync_source_chunk_counts(project, {"chunks": []}, repository)
        statuses = {
            str(s.id): (s.status, s.chunks_count) for s in await repository.list_all(project.id)
        }
    assert statuses[picture["id"]] == (SourceStatus.indexed, None)
    assert statuses[text["id"]] == (SourceStatus.error, 0)


# --------------------------------------------------------------------------
# The job's failure paths (a stub engine) and its key decision
# --------------------------------------------------------------------------


def _stub_engine(tmp_path: Path, body: str) -> str:
    """A shell script in place of the Python interpreter: `$out` is the
    `--out` directory, `empty_manifest` writes a manifest without figures."""
    manifest = json.dumps({"miner": MINER_VERSION, "sha256": "0" * 64, "figures": []})
    script = tmp_path / "engine.sh"
    script.write_text(
        "#!/bin/sh\n"
        'args="$*"; out=""\n'
        'while [ $# -gt 0 ]; do [ "$1" = --out ] && out="$2"; shift; done\n'
        f"empty_manifest() {{ mkdir -p \"$out\"; echo '{manifest}' > \"$out/figures.json\"; }}\n"
        f"{body}\n"
    )
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    return str(script)


@pytest.mark.parametrize(
    ("body", "overrides", "error", "attempts_left"),
    [
        ("exit 2", {}, "figures cannot be mined from this file", False),
        ("echo MemoryError >&2; exit 1", {}, "the file needs more memory than figure mining may use", False),
        ("exit 1", {}, "figure mining failed", True),
        (  # a traceback names its exception, never its text (URLs, paths, file contents)
            "echo 'Traceback (most recent call last):' >&2; echo 'httpx.ConnectError: https://x.invalid/?key=s3cret' >&2; exit 1",
            {},
            "figure mining failed (httpx.ConnectError)",
            True,
        ),
        (  # numpy's OpenBLAS could not allocate its thread pool under the limit (issue #256)
            "echo 'OpenBLAS error: Memory allocation still failed after 10 retries, giving up.' >&2; exit 1",
            {},
            "the file needs more memory than figure mining may use",
            False,
        ),
        ("echo 'something native went wrong' >&2; exit 1", {}, "figure mining failed", True),
        ("sleep 30", {"figures_mine_timeout_s": 0.5}, "figure mining took longer than 0.5 s", False),
        ("kill -SEGV $$", {}, "figure mining failed", True),
    ],
)
async def test_job_failures(
    authed_client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    file_storage: InMemoryFileStorage,
    tmp_path: Path,
    body: str,
    overrides: dict[str, Any],
    error: str,
    attempts_left: bool,
) -> None:
    project_id = await _project(authed_client)
    await _attach(authed_client, project_id, "report.pdf", b"%PDF-1.7 broken")
    settings = _settings(tmp_path, cli_python=_stub_engine(tmp_path, body), **overrides)
    started = asyncio.get_running_loop().time()
    job = await _run_job(session_factory, file_storage, settings)
    assert asyncio.get_running_loop().time() - started < 10
    assert job.error == error
    assert job.status == ("queued" if attempts_left else "failed")


async def test_a_process_the_miner_leaves_behind_neither_delays_nor_outlives_the_job(
    authed_client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    file_storage: InMemoryFileStorage,
    tmp_path: Path,
) -> None:
    """LibreOffice may keep the miner's output open after the miner is done:
    the job ends when the miner exits and kills what it left."""
    project_id = await _project(authed_client)
    await _attach(authed_client, project_id, "report.pdf", b"%PDF-1.7")
    pid_file = tmp_path / "helper.pid"
    body = f'empty_manifest; sleep 30 & echo $! > "{pid_file}"; exit 0'
    settings = _settings(tmp_path, cli_python=_stub_engine(tmp_path, body), figures_mine_timeout_s=20)
    started = asyncio.get_running_loop().time()
    job = await _run_job(session_factory, file_storage, settings)
    assert asyncio.get_running_loop().time() - started < 10
    assert (job.status, job.result) == ("succeeded", {"figures": 0, "kept": 0})
    helper = int(pid_file.read_text())
    for _ in range(50):
        try:
            os.kill(helper, 0)
        except ProcessLookupError:
            break
        status = Path(f"/proc/{helper}/stat")
        if status.exists() and status.read_text().split()[2] == "Z":
            break  # killed, waiting for init to reap it
        await asyncio.sleep(0.1)
    else:
        pytest.fail("the helper the miner left behind is still running")


@pytest.mark.parametrize(("vision_model", "describes"), [("", False), ("vision-model", True)])
async def test_the_miner_gets_api_keys_only_to_describe(
    authed_client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    file_storage: InMemoryFileStorage,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    vision_model: str,
    describes: bool,
) -> None:
    monkeypatch.setenv("AUTOGENBOOK_VISION_MODEL", vision_model)
    monkeypatch.setenv("AUTOGENBOOK_LLM_API_KEY", "sk-deployment")
    monkeypatch.setenv("TAVILY_API_KEY", "tvly-deployment")
    project_id = await _project(authed_client)
    await _attach(authed_client, project_id, "report.pdf", b"%PDF-1.7")
    dump = tmp_path / "seen"
    body = f'empty_manifest; echo "$args" > "{dump}.args"; env > "{dump}.env"; exit 0'
    settings = _settings(tmp_path, cli_python=_stub_engine(tmp_path, body))
    job = await _run_job(session_factory, file_storage, settings)
    assert job.status == "succeeded", job.error
    keys = [line.split("=", 1)[0] for line in Path(f"{dump}.env").read_text().splitlines() if "=" in line]
    assert ("--describe" in Path(f"{dump}.args").read_text()) is describes
    assert ("AUTOGENBOOK_LLM_API_KEY" in keys) is describes
    if not describes:
        assert not [key for key in keys if key.endswith("_API_KEY")]


async def test_describe_only_with_a_key_the_policy_allows(
    authed_client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    file_storage: InMemoryFileStorage,
    seeded_user,
    tmp_path: Path,
) -> None:
    project_id = await _project(authed_client)
    source = await _attach(authed_client, project_id, "report.pdf", b"%PDF-1.7")
    fernet = "a" * 43 + "="
    async with session_factory() as session:
        job = (await session.scalars(select(SourceJobRecord).where(SourceJobRecord.kind == "figures"))).one()

    async def decide(**overrides: Any):
        settings = _settings(tmp_path, **overrides)
        ctx = SourceJobContext(
            job=job, source=None, file=None, settings=settings,  # type: ignore[arg-type]
            _storage=file_storage, _renew_lease=None, _session_factory=session_factory,  # type: ignore[arg-type]
        )
        return await FiguresJob()._describe_key(ctx)

    assert (await decide()).allowed  # no per-user keys: the deployment key
    assert (await decide(llm_key_encryption_key=fernet)).allowed  # optional policy
    assert not (await decide(llm_key_encryption_key=fernet, llm_key_policy="required")).allowed
    cipher = LlmKeyCipher(fernet)
    async with session_factory() as session:
        await session.execute(
            update(UserRecord).where(UserRecord.id == seeded_user.id).values(llm_api_key_encrypted=cipher.encrypt("sk-owner"))
        )
        await session.commit()
    decision = await decide(llm_key_encryption_key=fernet, llm_key_policy="required")
    assert (decision.allowed, decision.api_key) == (True, "sk-owner")
    async with session_factory() as session:
        await session.execute(
            update(UserRecord).where(UserRecord.id == seeded_user.id).values(llm_api_key_encrypted="garbage")
        )
        await session.commit()
    assert not (await decide(llm_key_encryption_key=fernet)).allowed
    assert source["id"]


def test_engine_env_gives_the_vision_role_the_users_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AUTOGENBOOK_VISION_MODEL", "vision-model")
    monkeypatch.setenv("AUTOGENBOOK_VISION_API_KEY", "sk-deployment-vision")
    monkeypatch.delenv("AUTOGENBOOK_VISION_BASE_URL", raising=False)
    settings = get_settings()
    env = engine_env(settings, llm_api_key="sk-user")
    assert env["AUTOGENBOOK_VISION_MODEL"] == "vision-model"
    assert "AUTOGENBOOK_VISION_API_KEY" not in env and env["AUTOGENBOOK_LLM_API_KEY"] == "sk-user"
    monkeypatch.setenv("AUTOGENBOOK_VISION_BASE_URL", "https://vision.example/v1")
    assert engine_env(settings, llm_api_key="sk-user")["AUTOGENBOOK_VISION_API_KEY"] == "sk-deployment-vision"
    assert engine_env(settings)["AUTOGENBOOK_VISION_API_KEY"] == "sk-deployment-vision"


# --------------------------------------------------------------------------
# Pure parts
# --------------------------------------------------------------------------


def _record(key: str, *, sha: str = "a" * 64, excluded: bool = False, reason: str = "", description: str = "") -> FigureRecord:
    return FigureRecord(
        id=key, source_id="s", rel_path="s/x.pdf", locator="page", number=1, index=1, asset="page_1_1.png",
        width=10, height=10, sha256=sha, phash="0" * 16, origin="vector", caption="Original",
        excluded=excluded, exclude_reason=reason, description=description,
    )


def _row(key: str, **values: Any) -> SourceFigure:
    now = datetime.now(timezone.utc) - timedelta(days=1)
    base: dict[str, Any] = dict(
        id=uuid.uuid4(), project_id=uuid.uuid4(), source_id=uuid.uuid4(), figure_key=key, locator="page",
        number=1, position=1, label="", caption_original="Original", caption=None, context="",
        description="", kind="", origin="vector", width=10, height=10, sha256="a" * 64, phash="0" * 16,
        confidence=0.5, mined_excluded=False, mined_exclude_reason=None, user_excluded=None, bbox=None,
        storage_key="k", thumb_storage_key="t", source_sha256="f" * 64, miner=MINER_VERSION, created_at=now, updated_at=now,
        deleted_at=None,
    )
    return SourceFigure(**(base | values))


def test_merge_keeps_user_edits_revives_and_retires() -> None:
    now = datetime.now(timezone.utc)
    kept_by_user = _row("fig_a", user_excluded=False, caption="Mine", description="old words", kind="chart")
    set_aside = _row("fig_b", user_excluded=True)
    revived = _row("fig_c", deleted_at=now - timedelta(hours=1), caption="Back")
    retired = _row("fig_d")
    mined = SourceFigures(
        source_id="s", rel_path="s/x.pdf", sha256="e" * 64, directory=Path("."),
        figures=[
            _record("fig_a", excluded=True, reason="small"),
            _record("fig_b"),
            _record("fig_c", sha="b" * 64),
            _record("fig_e", excluded=True, reason="repeated"),
        ],
    )
    keys = {key: (f"i/{key}", f"t/{key}") for key in ("fig_a", "fig_b", "fig_c", "fig_e")}
    rows = {
        row.figure_key: row
        for row in merge_mined(
            [kept_by_user, set_aside, revived, retired], mined,
            project_id=uuid.uuid4(), source_id=uuid.uuid4(), storage_keys=keys, now=now,
        )
    }
    a, b, c, d, e = (rows[k] for k in ("fig_a", "fig_b", "fig_c", "fig_d", "fig_e"))
    assert (a.id, a.excluded, a.exclude_reason, a.caption) == (kept_by_user.id, False, None, "Mine")
    assert (a.description, a.kind) == ("old words", "chart")  # same image: kept
    assert (b.excluded, b.exclude_reason) == (True, USER_EXCLUDED)
    assert (c.id, c.deleted_at, c.caption, c.description) == (revived.id, None, "Back", "")
    assert d.deleted_at == now
    assert (e.excluded, e.exclude_reason, e.caption, e.storage_key) == (True, "repeated", None, "i/fig_e")
    assert all(row.source_sha256 == "e" * 64 for row in (a, b, c, e))


def test_merge_keeps_rebuilt_table_rows_until_a_re_mine_decides_otherwise() -> None:
    """Issue #281: a table picture's rebuilt rows follow the miner like its description: new rows
    replace them, a re-mine that kept the picture clears them, one that did not try keeps them,
    and a figure no longer classed as a table has none."""
    now = datetime.now(timezone.utc)
    rows = [["Discipline", "View"], ["Economics", "Sector"]]
    keys_ = ("fig_a", "fig_b", "fig_c", "fig_d")
    previous = [_row(key, kind="table", table_rows=rows, table_check="models") for key in keys_]
    rebuilt = _record("fig_a")
    rebuilt.kind, rebuilt.table, rebuilt.table_check = "table", [["Discipline", "View"], ["Economics", "Service sector"]], "models"
    picture = _record("fig_b")
    picture.kind = "table"
    picture.extra["table"] = "picture: the check model read it differently"
    untried = _record("fig_c")  # no vision model this time: kind and rows kept
    reclassified = _record("fig_d")
    reclassified.kind = "chart"
    mined = SourceFigures(source_id="s", rel_path="s/x.pdf", sha256="e" * 64, directory=Path("."), figures=[rebuilt, picture, untried, reclassified])
    keys = {key: (f"i/{key}", f"t/{key}") for key in keys_}
    out = {r.figure_key: r for r in merge_mined(previous, mined, project_id=uuid.uuid4(), source_id=uuid.uuid4(), storage_keys=keys, now=now)}
    assert (out["fig_a"].table_rows, out["fig_a"].table_check) == (rebuilt.table, "models")
    assert (out["fig_b"].table_rows, out["fig_b"].table_check) == ([], "")
    assert (out["fig_c"].kind, out["fig_c"].table_rows, out["fig_c"].table_check) == ("table", rows, "models")
    assert (out["fig_d"].kind, out["fig_d"].table_rows) == ("chart", [])


async def test_staged_sidecar_carries_rebuilt_tables(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A run gets the rows the API stored: it neither rebuilds the table again nor prints its picture."""
    from api.application import figures as figures_module

    row = _row("fig_t", kind="table", table_rows=[["A", "B"], ["1", "2"]], table_check="models", storage_key="figures/p/s/t.png")

    async def fake_download(_storage, _key, path):  # noqa: ANN001, ANN202
        path.write_bytes(b"png")

    monkeypatch.setattr(figures_module, "_download", fake_download)
    await stage_figures(tmp_path, [row], own_work=False, storage=None)  # type: ignore[arg-type]
    manifest = json.loads((tmp_path / ".figures" / "figures.json").read_text())
    [staged] = manifest["figures"]
    assert (staged["kind"], staged["table"], staged["table_check"]) == ("table", [["A", "B"], ["1", "2"]], "models")


def test_thumbnail_flattens_transparency(tmp_path: Path) -> None:
    from PIL import Image

    path = tmp_path / "logo.png"
    Image.new("RGBA", (1200, 600), (0, 0, 0, 0)).save(path)
    thumb = Image.open(io.BytesIO(thumbnail_jpeg(path)))
    assert (thumb.format, thumb.size) == ("JPEG", (320, 160))
    assert thumb.getpixel((10, 10)) == (255, 255, 255)


def test_figures_job_applies_to_minable_files() -> None:
    job = FiguresJob()
    for name, applies in (("a.pdf", True), ("b.PPTX", True), ("c.docx", True), ("d.png", True),
                          ("e.jpeg", True), ("f.md", False), ("g.txt", False)):
        file = type("F", (), {"filename": name})()
        assert job.applies_to(None, file) is applies  # type: ignore[arg-type]


def test_artifacts_skip_figures_and_bundle_the_markdown_zip(tmp_path: Path) -> None:
    (tmp_path / "figures").mkdir()
    (tmp_path / "figures" / "fig_1.png").write_bytes(b"png")
    (tmp_path / "Book.md").write_text("# Book")
    (tmp_path / "Book.zip").write_bytes(b"zip")
    assert collect_artifact_paths(tmp_path) == [
        (PurePosixPath("Book.md"), ArtifactKind.markdown),
        (PurePosixPath("Book.zip"), ArtifactKind.markdown_bundle),
    ]


# --------------------------------------------------------------------------
# Isolation, concurrency, migrations
# --------------------------------------------------------------------------


async def _seed_figure(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    storage: InMemoryFileStorage,
) -> tuple[str, dict, SourceFigure]:
    """A project with a source with one figure (row and image), no miner."""
    project_id = await _project(client)
    source = await _attach(client, project_id, "report.pdf", b"%PDF-1.7")
    figure = _row(
        "fig_seeded_page_1_1",
        project_id=uuid.UUID(project_id),
        source_id=uuid.UUID(source["id"]),
        storage_key="figures/seeded.png",
        thumb_storage_key="figures/seeded.thumb.jpg",
    )
    await storage.put(figure.storage_key, io.BytesIO(fx.logo_png()), "image/png")
    async with session_factory() as session:
        await SqlAlchemySourceFigureRepository(session).save_many([figure])
    return project_id, source, figure


async def test_figures_are_only_reachable_through_their_own_project(
    authed_client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    file_storage: InMemoryFileStorage,
) -> None:
    project_a, source, figure = await _seed_figure(authed_client, session_factory, file_storage)
    project_b = await _project(authed_client)
    own = f"/api/v1/projects/{project_a}"
    other = f"/api/v1/projects/{project_b}"
    assert (await authed_client.get(f"{own}/sources/{source['id']}/figures")).status_code == 200
    assert (await authed_client.get(f"{own}/figures/{figure.figure_key}/image")).status_code == 200
    assert (await authed_client.get(f"{other}/sources/{source['id']}/figures")).status_code == 404
    patched = await authed_client.patch(
        f"{other}/sources/{source['id']}/figures/{figure.id}", json={"caption": "hijacked"}
    )
    assert patched.status_code == 404
    assert (await authed_client.get(f"{other}/figures/{figure.figure_key}/image")).status_code == 404
    assert (await authed_client.get(f"{other}/figures")).json()["total"] == 0
    [unchanged] = (await authed_client.get(f"{own}/sources/{source['id']}/figures")).json()
    assert unchanged["caption"] == figure.caption_original


async def test_an_edit_made_while_the_source_is_mined_again_is_kept(
    authed_client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
    file_storage: InMemoryFileStorage,
) -> None:
    project_id, source, figure = await _seed_figure(authed_client, session_factory, file_storage)
    mined = SourceFigures(
        source_id="s", rel_path="s/report.pdf", sha256="e" * 64, directory=Path("."),
        figures=[_record(figure.figure_key, excluded=True, reason="small")],
    )
    keys = {figure.figure_key: (figure.storage_key, figure.thumb_storage_key)}
    async with session_factory() as session:
        repository = SqlAlchemySourceFigureRepository(session)
        existing = await repository.list_for_sync(figure.source_id)  # the job reads ...
        base = f"/api/v1/projects/{project_id}/sources/{source['id']}/figures/{figure.id}"
        response = await authed_client.patch(base, json={"caption": "Mine", "excluded": False})
        assert response.status_code == 200  # ... the user edits ...
        rows = merge_mined(
            existing, mined, project_id=figure.project_id, source_id=figure.source_id,
            storage_keys=keys, now=datetime.now(timezone.utc),
        )
        await repository.save_many(rows)  # ... the job saves what it read before
    [after] = (await authed_client.get(f"/api/v1/projects/{project_id}/sources/{source['id']}/figures")).json()
    assert (after["caption"], after["excluded"], after["excludeReason"]) == ("Mine", False, None)
    async with session_factory() as session:
        [row] = await SqlAlchemySourceFigureRepository(session).list_for_sync(figure.source_id)
    assert (row.mined_excluded, row.mined_exclude_reason, row.source_sha256) == (True, "small", "e" * 64)


def test_migrations_have_a_single_head() -> None:
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    config = Config(str(REPO_ROOT / "api" / "alembic.ini"))
    assert len(ScriptDirectory.from_config(config).get_heads()) == 1


_PG_URL = os.getenv("TEST_DATABASE_URL", "sqlite+aiosqlite://")


@pytest.mark.skipif(not _PG_URL.startswith("postgresql"), reason="the migrations run on Postgres only")
def test_migration_0036_queues_figures_for_sources_that_never_had_them(monkeypatch: pytest.MonkeyPatch) -> None:
    """Close-out item 4e: every live, mineable source without any `figures` job gets one queued
    job; a second upgrade (idempotence) queues nothing more; the downgrade removes only the
    unstarted backfill jobs."""
    import sqlalchemy as sa
    from alembic import command
    from alembic.config import Config

    url = _PG_URL.replace("+asyncpg", "+psycopg")
    monkeypatch.setenv("DATABASE_URL", url)
    get_settings.cache_clear()
    engine = sa.create_engine(url)
    config = Config()
    config.set_main_option("script_location", str(Path(__file__).resolve().parents[2] / "api" / "infrastructure" / "db" / "alembic"))

    def reset() -> None:
        with engine.begin() as conn:
            conn.execute(sa.text("DROP SCHEMA public CASCADE"))
            conn.execute(sa.text("CREATE SCHEMA public"))

    reset()
    try:
        command.upgrade(config, "0035_source_locator_count")
        add_migration_account(engine)
        project, gone = uuid.uuid4(), uuid.uuid4()
        rows = {  # name: (file, deleted source, deleted project, has a figures job)
            "old.pdf": (False, False, False), "deck.pptx": (False, False, False), "pic.png": (False, False, False),
            "notes.md": (False, False, False), "mined.pdf": (False, False, True), "removed.pdf": (True, False, False),
            "gone.pdf": (False, True, False),
        }
        ids = {name: uuid.uuid4() for name in rows}
        with engine.begin() as conn:
            for pid, deleted in ((project, None), (gone, "now()")):
                conn.execute(sa.text(
                    "INSERT INTO projects (id, title, subtitle, authors, topic, target_audience, total_pages_budget, "
                    "equation_frequency_level, do_consider_outline, do_consider_previous_sections, output_format, "
                    "max_outline_levels, llm_model, deleted_at) VALUES (:id, 't', 's', '[]', 'x', 'graduate', 10, 1, "
                    f"true, true, 'markdown', 3, 'm', {deleted or 'NULL'})"
                ), {"id": pid})
            for name, (removed, in_gone, mined) in rows.items():
                fid = uuid.uuid4()
                conn.execute(sa.text(
                    "INSERT INTO files (id, storage_key, filename, content_type, size_bytes, sha256, kind, kb_eligible, created_at) "
                    "VALUES (:id, :key, :name, 'application/pdf', 1, :sha, 'upload', true, now())"
                ), {"id": fid, "key": f"k/{name}", "name": name, "sha": "0" * 64})
                conn.execute(sa.text(
                    "INSERT INTO project_sources (id, project_id, file_id, source_type, status, created_at, deleted_at) "
                    f"VALUES (:id, :pid, :fid, 'pdf', 'ready', now(), {'now()' if removed else 'NULL'})"
                ), {"id": ids[name], "pid": gone if in_gone else project, "fid": fid})
                if mined:
                    conn.execute(sa.text(
                        "INSERT INTO source_jobs (id, project_id, source_id, kind, status, max_attempts) "
                        "VALUES (:id, :pid, :sid, 'figures', 'succeeded', 3)"
                    ), {"id": uuid.uuid4(), "pid": project, "sid": ids[name]})

        def queued() -> set[uuid.UUID]:
            with engine.connect() as conn:
                return set(conn.execute(sa.text(
                    "SELECT source_id FROM source_jobs WHERE kind = 'figures' AND status = 'queued'"
                )).scalars())

        with engine.begin() as conn:  # a queued figures job of the user's own: the downgrade keeps it
            conn.execute(sa.text(
                "INSERT INTO source_jobs (id, project_id, source_id, kind, status, max_attempts, payload) "
                "VALUES (:id, :pid, :sid, 'figures', 'queued', 3, '{}')"
            ), {"id": uuid.uuid4(), "pid": project, "sid": ids["notes.md"]})
        command.upgrade(config, "0036_backfill_figures_jobs")
        assert queued() == {ids["old.pdf"], ids["deck.pptx"], ids["pic.png"], ids["notes.md"]}
        with engine.connect() as conn:
            now = conn.execute(sa.text("SELECT now()")).scalar_one()
            due = sorted(conn.execute(sa.text(
                "SELECT available_at FROM source_jobs WHERE payload @> '{\"backfill\": \"0036\"}'"
            )).scalars())
        # Not before the previous workers are gone (a rollout), then one minute apart.
        assert len(due) == 3 and (due[0] - now).total_seconds() > 19 * 60
        assert (due[-1] - due[0]).total_seconds() >= 120
        command.downgrade(config, "0035_source_locator_count")
        assert queued() == {ids["notes.md"]}
        with engine.begin() as conn:
            conn.execute(sa.text("DELETE FROM source_jobs WHERE source_id = :sid"), {"sid": ids["notes.md"]})
        command.upgrade(config, "head")
        assert queued() == {ids["old.pdf"], ids["deck.pptx"], ids["pic.png"]}
    finally:
        reset()
        engine.dispose()
        get_settings.cache_clear()


@pytest.mark.skipif(not _PG_URL.startswith("postgresql"), reason="the migrations run on Postgres only")
def test_migration_0039_adds_table_rows_and_queues_sources_with_table_pictures(monkeypatch: pytest.MonkeyPatch) -> None:
    """Issue #281: the table columns appear; every live source of a live project with an active
    figure of kind `table` gets one queued `figures` job; a second upgrade queues nothing more;
    the downgrade removes only the unstarted backfill jobs and the columns."""
    import sqlalchemy as sa
    from alembic import command
    from alembic.config import Config

    url = _PG_URL.replace("+asyncpg", "+psycopg")
    monkeypatch.setenv("DATABASE_URL", url)
    get_settings.cache_clear()
    engine = sa.create_engine(url)
    config = Config()
    config.set_main_option("script_location", str(Path(__file__).resolve().parents[2] / "api" / "infrastructure" / "db" / "alembic"))

    def reset() -> None:
        with engine.begin() as conn:
            conn.execute(sa.text("DROP SCHEMA public CASCADE"))
            conn.execute(sa.text("CREATE SCHEMA public"))

    reset()
    try:
        command.upgrade(config, "0038_backfill_locator_counts")
        add_migration_account(engine)
        project, gone = uuid.uuid4(), uuid.uuid4()
        # name: (figure kind, figure deleted, source deleted, project deleted)
        rows = {
            "tables.pdf": ("table", False, False, False), "charts.pdf": ("chart", False, False, False),
            "old-table.pdf": ("table", True, False, False), "removed.pdf": ("table", False, True, False),
            "gone.pdf": ("table", False, False, True),
        }
        ids = {name: uuid.uuid4() for name in rows}
        with engine.begin() as conn:
            for pid, deleted in ((project, None), (gone, "now()")):
                conn.execute(sa.text(
                    "INSERT INTO projects (id, title, subtitle, authors, topic, target_audience, total_pages_budget, "
                    "equation_frequency_level, do_consider_outline, do_consider_previous_sections, output_format, "
                    "max_outline_levels, llm_model, deleted_at) VALUES (:id, 't', 's', '[]', 'x', 'graduate', 10, 1, "
                    f"true, true, 'markdown', 3, 'm', {deleted or 'NULL'})"
                ), {"id": pid})
            for name, (kind, figure_gone, removed, in_gone) in rows.items():
                fid, pid = uuid.uuid4(), gone if in_gone else project
                conn.execute(sa.text(
                    "INSERT INTO files (id, storage_key, filename, content_type, size_bytes, sha256, kind, kb_eligible, created_at) "
                    "VALUES (:id, :key, :name, 'application/pdf', 1, :sha, 'upload', true, now())"
                ), {"id": fid, "key": f"k/{name}", "name": name, "sha": "0" * 64})
                conn.execute(sa.text(
                    "INSERT INTO project_sources (id, project_id, file_id, source_type, status, created_at, deleted_at) "
                    f"VALUES (:id, :pid, :fid, 'pdf', 'ready', now(), {'now()' if removed else 'NULL'})"
                ), {"id": ids[name], "pid": pid, "fid": fid})
                conn.execute(sa.text(
                    "INSERT INTO source_figures (id, project_id, source_id, figure_key, locator, number, position, kind, origin, "
                    "width, height, sha256, phash, confidence, mined_excluded, storage_key, thumb_storage_key, source_sha256, "
                    f"miner, created_at, updated_at, deleted_at) VALUES (:id, :pid, :sid, 'fig_k', 'page', 1, 1, :kind, 'raster', "
                    f"10, 10, :sha, '0', 0.5, false, 'k', 't', :sha, 'm', now(), now(), {'now()' if figure_gone else 'NULL'})"
                ), {"id": uuid.uuid4(), "pid": pid, "sid": ids[name], "kind": kind, "sha": "0" * 64})

        def queued() -> set[uuid.UUID]:
            with engine.connect() as conn:
                return set(conn.execute(sa.text(
                    "SELECT source_id FROM source_jobs WHERE payload @> '{\"backfill\": \"0039\"}'"
                )).scalars())

        command.upgrade(config, "0039_figure_tables")
        assert queued() == {ids["tables.pdf"]}
        with engine.connect() as conn:
            assert conn.execute(sa.text("SELECT table_rows, table_check FROM source_figures LIMIT 1")).one() == ([], "")
            now = conn.execute(sa.text("SELECT now()")).scalar_one()
            due = conn.execute(sa.text("SELECT available_at FROM source_jobs WHERE payload @> '{\"backfill\": \"0039\"}'")).scalar_one()
        assert (due - now).total_seconds() > 19 * 60  # not before the previous workers are gone
        command.downgrade(config, "0038_backfill_locator_counts")
        assert queued() == set()
        with engine.connect() as conn:
            assert "table_rows" not in {c["name"] for c in sa.inspect(conn).get_columns("source_figures")}
        command.upgrade(config, "head")
        with engine.begin() as conn:  # a started backfill job: the downgrade keeps it, the upgrade queues no second
            conn.execute(sa.text("UPDATE source_jobs SET attempts = 1 WHERE payload @> '{\"backfill\": \"0039\"}'"))
        command.downgrade(config, "0038_backfill_locator_counts")
        command.upgrade(config, "head")
        assert len(queued()) == 1
    finally:
        reset()
        engine.dispose()
        get_settings.cache_clear()


@pytest.mark.skipif(not _PG_URL.startswith("postgresql"), reason="the migrations run on Postgres only")
def test_migration_0042_queues_sources_whose_table_pictures_were_not_rebuilt(monkeypatch: pytest.MonkeyPatch) -> None:
    """Issue #333: every live source of a live project with an active table figure that has no
    rows gets one queued `figures` job, due after the rollout; a source whose tables are all
    rebuilt does not; a second upgrade queues nothing more; the downgrade removes only the
    unstarted backfill jobs."""
    import sqlalchemy as sa
    from alembic import command
    from alembic.config import Config

    url = _PG_URL.replace("+asyncpg", "+psycopg")
    monkeypatch.setenv("DATABASE_URL", url)
    get_settings.cache_clear()
    engine = sa.create_engine(url)
    config = Config()
    config.set_main_option("script_location", str(Path(__file__).resolve().parents[2] / "api" / "infrastructure" / "db" / "alembic"))

    def reset() -> None:
        with engine.begin() as conn:
            conn.execute(sa.text("DROP SCHEMA public CASCADE"))
            conn.execute(sa.text("CREATE SCHEMA public"))

    reset()
    try:
        command.upgrade(config, "0041_review_rounds")
        add_migration_account(engine)
        project, gone = uuid.uuid4(), uuid.uuid4()
        # name: (figure kind, table rows, figure deleted, source deleted, project deleted)
        rows = {
            "picture.pdf": ("table", "[]", False, False, False),
            "rebuilt.pdf": ("table", '[["a", "b"], ["1", "2"]]', False, False, False),
            "chart.pdf": ("chart", "[]", False, False, False),
            "old.pdf": ("table", "[]", True, False, False),
            "removed.pdf": ("table", "[]", False, True, False),
            "gone.pdf": ("table", "[]", False, False, True),
            "busy.pdf": ("table", "[]", False, False, False),  # a figures job is queued already
        }
        ids = {name: uuid.uuid4() for name in rows}
        with engine.begin() as conn:
            for pid, deleted in ((project, None), (gone, "now()")):
                conn.execute(sa.text(
                    "INSERT INTO projects (id, title, subtitle, authors, topic, target_audience, total_pages_budget, "
                    "equation_frequency_level, do_consider_outline, do_consider_previous_sections, output_format, "
                    "max_outline_levels, llm_model, deleted_at) VALUES (:id, 't', 's', '[]', 'x', 'graduate', 10, 1, "
                    f"true, true, 'markdown', 3, 'm', {deleted or 'NULL'})"
                ), {"id": pid})
            for name, (kind, table_rows, figure_gone, removed, in_gone) in rows.items():
                fid, pid = uuid.uuid4(), gone if in_gone else project
                conn.execute(sa.text(
                    "INSERT INTO files (id, storage_key, filename, content_type, size_bytes, sha256, kind, kb_eligible, created_at) "
                    "VALUES (:id, :key, :name, 'application/pdf', 1, :sha, 'upload', true, now())"
                ), {"id": fid, "key": f"k/{name}", "name": name, "sha": "0" * 64})
                conn.execute(sa.text(
                    "INSERT INTO project_sources (id, project_id, file_id, source_type, status, created_at, deleted_at) "
                    f"VALUES (:id, :pid, :fid, 'pdf', 'ready', now(), {'now()' if removed else 'NULL'})"
                ), {"id": ids[name], "pid": pid, "fid": fid})
                conn.execute(sa.text(
                    "INSERT INTO source_figures (id, project_id, source_id, figure_key, locator, number, position, kind, origin, "
                    "width, height, sha256, phash, confidence, mined_excluded, storage_key, thumb_storage_key, source_sha256, "
                    "miner, table_rows, created_at, updated_at, deleted_at) VALUES (:id, :pid, :sid, 'fig_k', 'page', 1, 1, :kind, "
                    "'raster', 10, 10, :sha, '0', 0.5, false, 'k', 't', :sha, 'm', CAST(:rows AS jsonb), now(), now(), "
                    f"{'now()' if figure_gone else 'NULL'})"
                ), {"id": uuid.uuid4(), "pid": pid, "sid": ids[name], "kind": kind, "sha": "0" * 64, "rows": table_rows})

            conn.execute(sa.text(
                "INSERT INTO source_jobs (id, project_id, source_id, kind, status, payload, max_attempts, available_at) "
                "VALUES (:id, :pid, :sid, 'figures', 'queued', '{}', 3, now())"
            ), {"id": uuid.uuid4(), "pid": project, "sid": ids["busy.pdf"]})

        def queued() -> set[uuid.UUID]:
            with engine.connect() as conn:
                return set(conn.execute(sa.text(
                    "SELECT source_id FROM source_jobs WHERE payload @> '{\"backfill\": \"0042\"}'"
                )).scalars())

        command.upgrade(config, "0042_table_pictures_again")
        assert queued() == {ids["picture.pdf"]}
        with engine.connect() as conn:
            now = conn.execute(sa.text("SELECT now()")).scalar_one()
            due = conn.execute(sa.text("SELECT available_at FROM source_jobs WHERE payload @> '{\"backfill\": \"0042\"}'")).scalar_one()
        assert (due - now).total_seconds() > 19 * 60  # not before the previous workers are gone
        command.downgrade(config, "0041_review_rounds")
        assert queued() == set()
        command.upgrade(config, "head")
        with engine.begin() as conn:  # a started backfill job: the downgrade keeps it, the upgrade queues no second
            conn.execute(sa.text("UPDATE source_jobs SET attempts = 1 WHERE payload @> '{\"backfill\": \"0042\"}'"))
        command.downgrade(config, "0041_review_rounds")
        command.upgrade(config, "head")
        assert len(queued()) == 1
    finally:
        reset()
        engine.dispose()
        get_settings.cache_clear()
