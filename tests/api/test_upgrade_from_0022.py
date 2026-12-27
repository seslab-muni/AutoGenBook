"""The upgrade prod takes: from `0022_users_llm_api_key` to head in one `alembic upgrade head`
(pre-prod check, issue #234). Synthetic rows shaped like prod's at 0022 - projects that already
have owners, one soft-deleted, runs started by someone else, locked and reviewed sections, live
and removed sources (with and without a file), uploads and run artifacts - must come out with
nothing lost or rewritten, the owners' decisions applied (one owner each, collaborators become
editors, nobody an administrator) and the backfill jobs queued for live sources only."""

from __future__ import annotations

import os
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from api.core.settings import get_settings

REPO_ROOT = Path(__file__).resolve().parents[2]
_PG_URL = os.getenv("TEST_DATABASE_URL", "sqlite+aiosqlite://")

# Columns the later revisions must leave exactly as they were.
_KEPT = {
    "users": "id, email, display_name, password_hash, is_active, llm_api_key_encrypted, llm_api_key_last4",
    "projects": "id, owner_id, title, llm_model, output_format, deleted_at",
    "runs": "id, project_id, kind, status, options, started_by, error, total_tokens",
    "outline_nodes": "id, project_id, parent_id, title, content_markdown, status, rag_citations, "
    "reviewer_score, reviewer_notes, content_locked, deleted_at",
    "project_sources": "id, project_id, file_id, source_type, status, description, deleted_at",
    "files": "id, storage_key, filename, kind, sha256",
    "run_artifacts": "id, run_id, file_id, kind, relative_path",
    "run_events": "id, run_id, seq, stage, message, payload",
}


def _snapshot(conn) -> dict[str, list[tuple]]:
    import sqlalchemy as sa

    return {
        table: [tuple(row) for row in conn.execute(sa.text(f"SELECT {cols} FROM {table} ORDER BY id")).all()]
        for table, cols in _KEPT.items()
    }


@pytest.mark.skipif(not _PG_URL.startswith("postgresql"), reason="the migrations run on Postgres only")
def test_upgrade_from_0022_keeps_prod_shaped_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    import sqlalchemy as sa
    from alembic import command
    from alembic.config import Config

    url = _PG_URL.replace("+asyncpg", "+psycopg")
    monkeypatch.setenv("DATABASE_URL", url)
    monkeypatch.delenv("PROJECT_OWNER_FALLBACK_EMAIL", raising=False)
    get_settings.cache_clear()
    engine = sa.create_engine(url)
    config = Config()
    config.set_main_option("script_location", str(REPO_ROOT / "api" / "infrastructure" / "db" / "alembic"))

    def reset() -> None:
        with engine.begin() as conn:
            conn.execute(sa.text("DROP SCHEMA public CASCADE"))
            conn.execute(sa.text("CREATE SCHEMA public"))

    reset()
    try:
        command.upgrade(config, "0022_users_llm_api_key")
        t0 = datetime(2026, 10, 1, tzinfo=timezone.utc)
        users = {name: uuid.uuid4() for name in ("owner", "colleague", "student", "idle")}
        projects = {name: uuid.uuid4() for name in ("book", "shared", "removed")}
        files = {name: uuid.uuid4() for name in ("pdf", "pptx", "md", "txt", "gone", "artifact")}
        sources = {name: uuid.uuid4() for name in ("pdf", "pptx", "md", "txt", "web", "removed")}
        runs = {name: uuid.uuid4() for name in ("full", "export", "other", "removed")}
        chapter, section = uuid.uuid4(), uuid.uuid4()
        with engine.begin() as conn:
            for index, (name, uid) in enumerate(users.items()):
                conn.execute(
                    sa.text(
                        "INSERT INTO users (id, email, display_name, password_hash, created_at, "
                        "llm_api_key_encrypted, llm_api_key_last4, llm_api_key_updated_at) "
                        "VALUES (:id, :email, :name, :hash, :created, :key, :last4, :created)"
                    ),
                    {
                        "id": uid, "email": f"{name}@example.org", "name": name.title(),
                        "hash": f"$argon2id$v=19$m=65536,t=3,p=4${name}$hash",
                        "created": t0 + timedelta(days=index),
                        "key": f"gAAAAAB-{name}" if name != "idle" else None,
                        "last4": "abcd" if name != "idle" else None,
                    },
                )
            owners = {"book": users["owner"], "shared": users["colleague"], "removed": users["owner"]}
            for index, (name, pid) in enumerate(projects.items()):
                conn.execute(
                    sa.text(
                        "INSERT INTO projects (id, owner_id, title, subtitle, authors, topic, target_audience, "
                        "total_pages_budget, equation_frequency_level, do_consider_outline, "
                        "do_consider_previous_sections, output_format, max_outline_levels, created_at, "
                        "deleted_at, llm_model) VALUES (:id, :owner, :title, '', '[\"A\"]', 't', 'graduate', 30, 2, "
                        "true, true, 'markdown', 3, :created, :deleted, :model)"
                    ),
                    {
                        "id": pid, "owner": owners[name], "title": name, "created": t0 + timedelta(days=index),
                        "deleted": t0 + timedelta(days=20) if name == "removed" else None,
                        "model": "gpt-oss-120b" if name == "removed" else "qwen3.8-flash-next",
                    },
                )
            for name, fid in files.items():
                ext = {"artifact": "md"}.get(name, name if name != "gone" else "pdf")
                conn.execute(
                    sa.text(
                        "INSERT INTO files (id, storage_key, filename, content_type, size_bytes, sha256, kind, "
                        "kb_eligible, created_at) VALUES (:id, :key, :fn, 'application/octet-stream', 10, :sha, "
                        ":kind, true, :created)"
                    ),
                    {
                        "id": fid, "key": f"k/{name}", "fn": f"Some File {name.upper()}.{ext.upper()}",
                        "sha": name[0] * 64, "kind": "artifact" if name == "artifact" else "upload", "created": t0,
                    },
                )
            book, shared = projects["book"], projects["shared"]
            source_rows = {
                "pdf": (book, files["pdf"], "pdf", None), "pptx": (book, files["pptx"], "ppt", None),
                "md": (book, files["md"], "md", None), "txt": (shared, files["txt"], "txt", None),
                "web": (book, None, "url", None), "removed": (book, files["gone"], "pdf", t0 + timedelta(days=5)),
            }
            for name, (pid, fid, stype, deleted) in source_rows.items():
                conn.execute(
                    sa.text(
                        "INSERT INTO project_sources (id, project_id, file_id, source_type, status, created_at, "
                        "deleted_at, url) VALUES (:id, :pid, :fid, :type, 'indexed', :created, :deleted, :url)"
                    ),
                    {
                        "id": sources[name], "pid": pid, "fid": fid, "type": stype, "created": t0,
                        "deleted": deleted, "url": "https://example.org" if fid is None else None,
                    },
                )
            for node, parent, title, content in (
                (chapter, None, "Chapter", ""),
                (section, chapter, "Section", "Text with a citation [@kb:abc]."),
            ):
                conn.execute(
                    sa.text(
                        "INSERT INTO outline_nodes (id, project_id, parent_id, order_index, title, target_pages, "
                        "word_budget, equation_density_level, math_level, content_markdown, status, rag_citations, "
                        "reviewer_score, reviewer_notes, content_locked) VALUES (:id, :pid, :parent, 0, :title, 2, "
                        "500, 2, 'introductory', :content, :status, :cites, :score, :notes, :locked)"
                    ),
                    {
                        "id": node, "pid": book, "parent": parent, "title": title, "content": content,
                        "status": "compiled" if content else "not_started",
                        "cites": '[{"rid": "abc", "page": 3}]' if content else "[]",
                        "score": 7.5 if content else None, "notes": "Old review JSON {\"issues\": []}" if content else None,
                        "locked": bool(content),
                    },
                )
            run_rows = {
                "full": (book, "full", "succeeded", users["owner"], '{"pages": 30, "legacy": true}'),
                "export": (book, "export", "failed", users["student"], '{"format": "pdf"}'),
                "other": (shared, "full", "cancelled", users["owner"], "{}"),
                "removed": (projects["removed"], "full", "succeeded", users["colleague"], "{}"),
            }
            for index, (name, (pid, kind, status, starter, options)) in enumerate(run_rows.items()):
                conn.execute(
                    sa.text(
                        "INSERT INTO runs (id, project_id, kind, status, options, work_dir, started_by, queued_at, "
                        "finished_at, total_tokens) VALUES (:id, :pid, :kind, :status, CAST(:options AS jsonb), :wd, "
                        ":starter, :queued, :queued, 1000)"
                    ),
                    {
                        "id": runs[name], "pid": pid, "kind": kind, "status": status, "options": options,
                        "wd": f"/app/runs/{name}", "starter": starter, "queued": t0 + timedelta(hours=index),
                    },
                )
            conn.execute(
                sa.text(
                    "INSERT INTO run_artifacts (id, run_id, file_id, kind, relative_path) "
                    "VALUES (:id, :run, :file, 'markdown', 'out/book.md')"
                ),
                {"id": uuid.uuid4(), "run": runs["full"], "file": files["artifact"]},
            )
            conn.execute(
                sa.text(
                    "INSERT INTO run_events (run_id, seq, ts, level, stage, message, payload) "
                    "VALUES (:run, 1, :ts, 'info', 'done', 'finished', '{\"ok\": true}')"
                ),
                {"run": runs["full"], "ts": t0},
            )
            before = _snapshot(conn)

        command.upgrade(config, "head")

        with engine.connect() as conn:
            assert _snapshot(conn) == before
            assert conn.execute(sa.text("SELECT count(*) FROM projects WHERE owner_id IS NULL")).scalar() == 0
            assert conn.execute(sa.text("SELECT count(*) FROM users WHERE is_admin")).scalar() == 0
            members = set(conn.execute(sa.text(
                "SELECT p.title, u.display_name, m.role FROM project_members m "
                "JOIN projects p ON p.id = m.project_id JOIN users u ON u.id = m.user_id WHERE m.deleted_at IS NULL"
            )).all())
            # A run started by someone other than the owner makes them an editor, in a removed project too.
            assert members == {
                ("book", "Student", "editor"), ("shared", "Owner", "editor"), ("removed", "Colleague", "editor")
            }
            jobs = set(conn.execute(sa.text(
                "SELECT s.kind, j.kind FROM source_jobs j JOIN (VALUES "
                + ", ".join(f"('{name}', CAST('{sid}' AS uuid))" for name, sid in sources.items())
                + ") AS s(kind, id) ON s.id = j.source_id"
            )).all())
            assert jobs == {
                ("pdf", "bibliography"), ("pptx", "bibliography"), ("md", "bibliography"), ("txt", "bibliography"),
                ("pdf", "figures"), ("pptx", "figures"),
                ("pdf", "locators"), ("pptx", "locators"),
            }
            counts = dict(conn.execute(sa.text(
                "SELECT s.id, s.locator_count FROM project_sources s"
            )).all())
            assert counts[sources["md"]] == 0 and counts[sources["txt"]] == 0 and counts[sources["pdf"]] is None
            uploaders = dict(conn.execute(sa.text("SELECT id, uploaded_by FROM files")).all())
            assert uploaders[files["pdf"]] == users["owner"] and uploaders[files["txt"]] == users["colleague"]
            assert uploaders[files["gone"]] is None and uploaders[files["artifact"]] is None
            assert conn.execute(sa.text("SELECT count(*) FROM section_versions")).scalar() == 0
            # Issue #484: chapter digests are on for every project, removed ones too; turning them on
            # drafts nothing (no digest, no run: the runs are in the snapshot above).
            assert dict(conn.execute(sa.text("SELECT title, chapter_digests FROM projects")).all()) == {
                "book": True, "shared": True, "removed": True,
            }
            assert conn.execute(sa.text("SELECT count(*) FROM chapter_digests")).scalar() == 0

        # A second start (every api pod runs it) changes nothing.
        command.upgrade(config, "head")
        with engine.connect() as conn:
            assert _snapshot(conn) == before
            assert conn.execute(sa.text("SELECT count(*) FROM source_jobs")).scalar() == 8
    finally:
        reset()
        engine.dispose()
        get_settings.cache_clear()
