from __future__ import annotations

import uuid
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Mapped, mapped_column, relationship

from api.core.db import Base
from api.domain.models import (
    ArtifactKind,
    MathLevel,
    NodeStatus,
    OutputFormat,
    RunKind,
    RunStatus,
    SourceStatus,
    SourceType,
    TargetAudience,
)


def _jsonb() -> sa.types.TypeEngine:
    # JSONB on Postgres (as specced), a plain JSON column on SQLite so the
    # test suite can build the schema with Base.metadata.create_all.
    return postgresql.JSONB().with_variant(sa.JSON(), "sqlite")


class UserRecord(Base):
    __tablename__ = "users"

    id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, primary_key=True, default=uuid.uuid4)
    # Always stored lowercased (`AuthService`/`api/scripts/users.py` both
    # normalize before writing) so `get_by_email` can do a plain equality
    # lookup instead of a case-insensitive one.
    email: Mapped[str] = mapped_column(sa.Text, unique=True, nullable=False)
    display_name: Mapped[str] = mapped_column(sa.Text, nullable=False)
    password_hash: Mapped[str] = mapped_column(sa.Text, nullable=False)
    is_active: Mapped[bool] = mapped_column(sa.Boolean, nullable=False, default=True, server_default=sa.true())
    # Issue #348: sees the accounts screen, may call `/api/v1/admin/...`. Set only by the CLI
    # (`python -m api.scripts.users set-admin`), never through the API.
    is_admin: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, default=False, server_default=sa.false()
    )
    # Bumped on every password change; `AuthService.verify_token` rejects any
    # token whose `iat` predates this, so rotating a password is also "log
    # everyone out of that account" - the only revocation story #96 needs.
    password_changed_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
    )
    # Per-user LLM key: Fernet ciphertext (`api/core/secrets.py`), never the plain key.
    # `last4` is the only part ever shown back to the user; all three are NULL when no
    # key is stored (the user's runs then use the deployment key, subject to
    # `LLM_KEY_POLICY`).
    llm_api_key_encrypted: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    llm_api_key_last4: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    llm_api_key_updated_at: Mapped[datetime | None] = mapped_column(
        sa.DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True),
        server_default=sa.func.now(),
        onupdate=sa.func.now(),
        nullable=False,
    )


class ProjectRecord(Base):
    __tablename__ = "projects"
    __table_args__ = (
        sa.CheckConstraint(
            "total_pages_budget BETWEEN 5 AND 2000", name="ck_projects_total_pages_budget"
        ),
        sa.CheckConstraint(
            "equation_frequency_level BETWEEN 1 AND 5",
            name="ck_projects_equation_frequency_level",
        ),
        sa.CheckConstraint(
            "max_outline_levels BETWEEN 1 AND 5", name="ck_projects_max_outline_levels"
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, primary_key=True, default=uuid.uuid4)
    # Issue #341: exactly one owner, always (migration 0046). Accounts are never
    # deleted, only deactivated, so the FK refuses a delete (RESTRICT).
    owner_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid, sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    title: Mapped[str] = mapped_column(sa.Text, nullable=False)
    subtitle: Mapped[str] = mapped_column(sa.Text, nullable=False)
    authors: Mapped[list[str]] = mapped_column(_jsonb(), nullable=False, default=list)
    topic: Mapped[str] = mapped_column(sa.Text, nullable=False)
    target_audience: Mapped[TargetAudience] = mapped_column(
        sa.Enum(
            TargetAudience,
            name="target_audience",
            values_callable=lambda enum_cls: [member.value for member in enum_cls],
        ),
        nullable=False,
    )
    total_pages_budget: Mapped[int] = mapped_column(sa.Integer, nullable=False)
    equation_frequency_level: Mapped[int] = mapped_column(sa.Integer, nullable=False)
    do_consider_outline: Mapped[bool] = mapped_column(sa.Boolean, nullable=False)
    do_consider_previous_sections: Mapped[bool] = mapped_column(sa.Boolean, nullable=False)
    output_format: Mapped[OutputFormat] = mapped_column(
        sa.Enum(
            OutputFormat,
            name="output_format",
            values_callable=lambda enum_cls: [member.value for member in enum_cls],
        ),
        nullable=False,
    )
    max_outline_levels: Mapped[int] = mapped_column(sa.Integer, nullable=False)
    additional_requirements: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    # Issue #128: always a concrete model id - `ProjectService.create` resolves it from
    # `AUTOGENBOOK_LLM_MODEL`/`FALLBACK_LLM_MODEL` when the caller doesn't supply one, and
    # migration `0017_projects_llm_model` backfilled every pre-existing row the same way.
    llm_model: Mapped[str] = mapped_column(sa.Text, nullable=False)
    last_run_id: Mapped[uuid.UUID | None] = mapped_column(sa.Uuid, nullable=True)
    # Issue #185: bumped by every structural outline write (insert, delete,
    # move, replace) in `SqlAlchemyOutlineRepository`; the outline's ETag.
    outline_version: Mapped[int] = mapped_column(
        sa.Integer, nullable=False, default=0, server_default="0"
    )
    # Issue #185: output language (ISO 639-1); NULL = detected by the engine.
    language: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    # Issue #176: a CSL style id (`engine.assemble.styles`); NULL = the
    # engine's default for the book's language.
    citation_style: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    # Issue #249: "Extended reviews" (the engine's `--extended-reviews`).
    extended_reviews: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, default=False, server_default=sa.false()
    )
    # Issue #384: exports close with a statement of how AI was used.
    ai_statement: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, default=False, server_default=sa.false()
    )
    # Issue #449: a summary and key terms close each chapter, a glossary the book; on by default (#484).
    chapter_digests: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, default=True, server_default=sa.true()
    )
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True),
        server_default=sa.func.now(),
        onupdate=sa.func.now(),
        nullable=False,
    )
    # Soft delete (issue #57): `DELETE /projects/{id}` only ever sets this,
    # following the same pattern sources/outline nodes already use - never a
    # SQL `DELETE`, so the project's `runs` rows (and everything cascading
    # from them: `run_artifacts`, `run_events`) stay in place. A hard
    # `session.delete` here used to cascade those away out from under
    # in-flight work: a run still `running` when its project's `DELETE`
    # returned 204 left the worker's `append_batch`/`_finalize` hitting an
    # FK violation or an `assert record is not None` against a row that no
    # longer existed, with the CLI subprocess still running unattended.
    # `SqlAlchemyProjectRepository.get`/`list` filter this out; `delete`
    # additionally refuses (409) while a run is still active for the
    # project - see `ProjectService.delete`.
    deleted_at: Mapped[datetime | None] = mapped_column(
        sa.DateTime(timezone=True), nullable=True
    )

    # `delete` above never issues a SQL `DELETE` through the ORM (soft
    # delete only, issue #57), so this relationship's `cascade` never
    # actually fires - cascading deletes are the `ON DELETE CASCADE` FK on
    # `project_sources.project_id`, enforced by Postgres directly. Nothing
    # reads `.sources` as an ORM attribute either (`SourceService`/
    # `ProjectService` both go through `SourceRepository`/counted queries
    # instead), so `lazy="selectin"` was pure overhead: every `session.get
    # (ProjectRecord, ...)` - which `_require_project` in sources/outline/
    # runs services calls on every request - issued an extra `SELECT
    # project_sources` to eagerly load a relationship nothing looked at
    # (issue #51). `lazy="raise"` turns any future accidental access into a
    # loud `InvalidRequestError` instead of a silent per-request query.
    sources: Mapped[list["SourceRecord"]] = relationship(
        "SourceRecord",
        cascade="all, delete-orphan",
        lazy="raise",
    )


MEMBER_ROLES_SQL = "role IN ('editor', 'reviewer', 'reader')"
ACCOUNT_TOKEN_PENDING_SQL = "used_at IS NULL AND revoked_at IS NULL"


class AccountTokenRecord(Base):
    """A one-time link handed over by hand (issue #348): `password` sets an account's
    password, `invite` lets an e-mail join a project with a role. Only the SHA-256 of the token
    is stored; used, expired and revoked rows stay."""

    __tablename__ = "account_tokens"
    __table_args__ = (
        sa.CheckConstraint(
            "(kind = 'password' AND user_id IS NOT NULL AND project_id IS NULL AND role IS NULL)"
            " OR (kind = 'invite' AND project_id IS NOT NULL"
            " AND role IN ('editor', 'reviewer', 'reader'))",
            name="ck_account_tokens_kind",
        ),
        sa.Index("uq_account_tokens_token_hash", "token_hash", unique=True),
        sa.Index(
            "ix_account_tokens_project_pending",
            "project_id",
            postgresql_where=sa.text(ACCOUNT_TOKEN_PENDING_SQL),
            sqlite_where=sa.text(ACCOUNT_TOKEN_PENDING_SQL),
        ),
        sa.Index(
            "ix_account_tokens_user_pending",
            "user_id",
            postgresql_where=sa.text(ACCOUNT_TOKEN_PENDING_SQL),
            sqlite_where=sa.text(ACCOUNT_TOKEN_PENDING_SQL),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, primary_key=True, default=uuid.uuid4)
    kind: Mapped[str] = mapped_column(sa.Text, nullable=False)
    token_hash: Mapped[str] = mapped_column(sa.Text, nullable=False)
    email: Mapped[str] = mapped_column(sa.Text, nullable=False)
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=True
    )
    project_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=True
    )
    role: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
    )
    expires_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True), nullable=True)


class ProjectMemberRecord(Base):
    """A user's role in a project they do not own (issue #341). The owner is
    `projects.owner_id`, never a row here (the CHECK keeps `owner` out). Leaving
    or being removed soft-deletes the row (`deleted_at`, `removed_by`); a later
    share inserts a new one, so at most one live row per (project, user)."""

    __tablename__ = "project_members"
    __table_args__ = (
        sa.CheckConstraint(MEMBER_ROLES_SQL, name="ck_project_members_role"),
        sa.Index(
            "uq_project_members_active",
            "project_id",
            "user_id",
            unique=True,
            postgresql_where=sa.text("deleted_at IS NULL"),
            sqlite_where=sa.text("deleted_at IS NULL"),
        ),
        # The hub's "projects shared with me".
        sa.Index(
            "ix_project_members_user_active",
            "user_id",
            postgresql_where=sa.text("deleted_at IS NULL"),
            sqlite_where=sa.text("deleted_at IS NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, primary_key=True, default=uuid.uuid4)
    project_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid, sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    role: Mapped[str] = mapped_column(sa.Text, nullable=False)
    added_by: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
    )
    deleted_at: Mapped[datetime | None] = mapped_column(
        sa.DateTime(timezone=True), nullable=True
    )
    removed_by: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )


class SourceRecord(Base):
    __tablename__ = "project_sources"
    __table_args__ = (
        # Soft delete (`deleted_at`) means the same file can be re-attached
        # to a project after its previous source row was removed, so the
        # uniqueness constraint only applies to active (non-deleted) rows.
        sa.Index(
            "uq_project_sources_project_file_active",
            "project_id",
            "file_id",
            unique=True,
            postgresql_where=sa.text("deleted_at IS NULL"),
            sqlite_where=sa.text("deleted_at IS NULL"),
        ),
        sa.Index("ix_project_sources_project_id", "project_id"),
        # `SqlAlchemyFileRepository.is_referenced` filters on exactly this
        # (`file_id`, `deleted_at IS NULL`) on every `DELETE /files/{id}` -
        # unindexed, that was a sequential scan of the whole table (issue
        # #54). Partial on active rows only, matching what the query (and
        # the `uq_project_sources_project_file_active` index above) already
        # scope to.
        sa.Index(
            "ix_project_sources_file_id_active",
            "file_id",
            postgresql_where=sa.text("deleted_at IS NULL"),
            sqlite_where=sa.text("deleted_at IS NULL"),
        ),
        sa.CheckConstraint(
            "bib_status IN ('verified', 'suggested', 'manual', 'missing')",
            name="ck_project_sources_bib_status",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, primary_key=True, default=uuid.uuid4)
    project_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid, sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False
    )
    # Nullable so a soft-deleted row (`deleted_at` set) can detach from its
    # file (`SourceService.remove`) instead of the `RESTRICT` FK permanently
    # blocking deletion of a file whose only references have been removed.
    file_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("files.id", ondelete="RESTRICT"), nullable=True
    )
    source_type: Mapped[SourceType] = mapped_column(
        sa.Enum(
            SourceType,
            name="source_type",
            values_callable=lambda enum_cls: [member.value for member in enum_cls],
        ),
        nullable=False,
    )
    authors: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    year: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    doi: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    url: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    description: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    chunks_count: Mapped[int | None] = mapped_column(sa.Integer, nullable=True)
    status: Mapped[SourceStatus] = mapped_column(
        sa.Enum(
            SourceStatus,
            name="source_status",
            values_callable=lambda enum_cls: [member.value for member in enum_cls],
        ),
        nullable=False,
        default=SourceStatus.ready,
        server_default="ready",
    )
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
    )
    deleted_at: Mapped[datetime | None] = mapped_column(
        sa.DateTime(timezone=True), nullable=True
    )
    # Issue #175: the bibliographic record (one CSL-JSON item) and its
    # provenance; written by the `bibliography` source job and by users.
    # `none_as_null`: Python None is SQL NULL, never a JSON `null` (the job's
    # "never replace a record with none" filters on `IS NULL`).
    bib_record: Mapped[dict | None] = mapped_column(
        postgresql.JSONB(none_as_null=True).with_variant(sa.JSON(none_as_null=True), "sqlite"),
        nullable=True,
    )
    bib_status: Mapped[str] = mapped_column(
        sa.Text, nullable=False, default="missing", server_default="missing"
    )
    bib_source: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    bib_resolved_at: Mapped[datetime | None] = mapped_column(
        sa.DateTime(timezone=True), nullable=True
    )
    # Issue #187: the user made this source's pictures (no credit line).
    own_work: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, default=False, server_default=sa.false()
    )
    # How many pages (a PDF) or slides (a PPTX) the file has; None until the bibliography
    # job read it, and for formats without pages. The `[@` picker checks page numbers against it.
    locator_count: Mapped[int | None] = mapped_column(sa.Integer, nullable=True)


SOURCE_JOB_ACTIVE_SQL = "status IN ('queued', 'running')"


class SourceJobRecord(Base):
    """Upload-time background work on one source (`api.application.
    source_jobs`), claimed by the worker's source-job loop with `FOR UPDATE
    SKIP LOCKED` (`SqlAlchemySourceJobQueue`). `kind` is a plain string
    (handlers are registered in code); `status` is constrained by a CHECK."""

    __tablename__ = "source_jobs"
    __table_args__ = (
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'succeeded', 'failed', 'cancelled')",
            name="ck_source_jobs_status",
        ),
        # One active job per (source, kind): enqueue is an `INSERT ... ON
        # CONFLICT DO NOTHING` against this index.
        sa.Index(
            "uq_source_jobs_source_kind_active",
            "source_id",
            "kind",
            unique=True,
            postgresql_where=sa.text(SOURCE_JOB_ACTIVE_SQL),
            sqlite_where=sa.text(SOURCE_JOB_ACTIVE_SQL),
        ),
        # The claim query: queued rows whose backoff has elapsed, oldest first.
        sa.Index(
            "ix_source_jobs_claim",
            "available_at",
            postgresql_where=sa.text("status = 'queued'"),
            sqlite_where=sa.text("status = 'queued'"),
        ),
        # The stale-lease sweep.
        sa.Index(
            "ix_source_jobs_running_heartbeat",
            "heartbeat_at",
            postgresql_where=sa.text("status = 'running'"),
            sqlite_where=sa.text("status = 'running'"),
        ),
        # Latest job per kind for a page of sources (and the FK cascade).
        sa.Index("ix_source_jobs_source_kind_created", "source_id", "kind", "created_at"),
        sa.Index("ix_source_jobs_project_id", "project_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, primary_key=True, default=uuid.uuid4)
    project_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid, sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False
    )
    source_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid, sa.ForeignKey("project_sources.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[str] = mapped_column(sa.Text, nullable=False)
    status: Mapped[str] = mapped_column(sa.Text, nullable=False)
    payload: Mapped[dict] = mapped_column(
        _jsonb(), nullable=False, default=dict, server_default="{}"
    )
    result: Mapped[dict | None] = mapped_column(_jsonb(), nullable=True)
    error: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    attempts: Mapped[int] = mapped_column(
        sa.Integer, nullable=False, default=0, server_default="0"
    )
    max_attempts: Mapped[int] = mapped_column(sa.Integer, nullable=False)
    locked_by: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    heartbeat_at: Mapped[datetime | None] = mapped_column(
        sa.DateTime(timezone=True), nullable=True
    )
    available_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
    )
    started_at: Mapped[datetime | None] = mapped_column(
        sa.DateTime(timezone=True), nullable=True
    )
    finished_at: Mapped[datetime | None] = mapped_column(
        sa.DateTime(timezone=True), nullable=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
    )
    # Issue #341: who queued it; NULL for migration-queued and older jobs.
    requested_by: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )


class SourceFigureRecord(Base):
    """A figure mined from a source (issue #187, `api.domain.models.
    SourceFigure`); its image and thumbnail live in object storage under
    `figures/<project>/<source>/`. Soft-deleted when a re-mine no longer finds
    it, revived (with the user's edits) when it comes back."""

    __tablename__ = "source_figures"
    __table_args__ = (
        sa.CheckConstraint("alt_state IN ('none', 'drafted', 'confirmed')", name="ck_source_figures_alt_state"),
        sa.Index(
            "uq_source_figures_source_key_active",
            "source_id",
            "figure_key",
            unique=True,
            postgresql_where=sa.text("deleted_at IS NULL"),
            sqlite_where=sa.text("deleted_at IS NULL"),
        ),
        # The image route (by key within a project) and the project cascade.
        sa.Index("ix_source_figures_project_key", "project_id", "figure_key"),
        # Re-mining reads every row of a source, deleted ones included.
        sa.Index("ix_source_figures_source_id", "source_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, primary_key=True, default=uuid.uuid4)
    project_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid, sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False
    )
    source_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid, sa.ForeignKey("project_sources.id", ondelete="CASCADE"), nullable=False
    )
    figure_key: Mapped[str] = mapped_column(sa.Text, nullable=False)
    locator: Mapped[str] = mapped_column(sa.Text, nullable=False)
    number: Mapped[int | None] = mapped_column(sa.Integer, nullable=True)
    position: Mapped[int] = mapped_column(sa.Integer, nullable=False)
    label: Mapped[str] = mapped_column(sa.Text, nullable=False, server_default="")
    caption_original: Mapped[str] = mapped_column(sa.Text, nullable=False, server_default="")
    caption: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    context: Mapped[str] = mapped_column(sa.Text, nullable=False, server_default="")
    description: Mapped[str] = mapped_column(sa.Text, nullable=False, server_default="")
    kind: Mapped[str] = mapped_column(sa.Text, nullable=False, server_default="")
    origin: Mapped[str] = mapped_column(sa.Text, nullable=False)
    width: Mapped[int] = mapped_column(sa.Integer, nullable=False)
    height: Mapped[int] = mapped_column(sa.Integer, nullable=False)
    sha256: Mapped[str] = mapped_column(sa.CHAR(64), nullable=False)
    phash: Mapped[str] = mapped_column(sa.Text, nullable=False)
    confidence: Mapped[float] = mapped_column(sa.Float, nullable=False)
    mined_excluded: Mapped[bool] = mapped_column(sa.Boolean, nullable=False)
    mined_exclude_reason: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    user_excluded: Mapped[bool | None] = mapped_column(sa.Boolean, nullable=True)
    bbox: Mapped[list | None] = mapped_column(_jsonb(), nullable=True)
    storage_key: Mapped[str] = mapped_column(sa.Text, nullable=False)
    thumb_storage_key: Mapped[str] = mapped_column(sa.Text, nullable=False)
    source_sha256: Mapped[str] = mapped_column(sa.CHAR(64), nullable=False)
    miner: Mapped[str] = mapped_column(sa.Text, nullable=False)
    table_rows: Mapped[list] = mapped_column(_jsonb(), nullable=False, server_default=sa.text("'[]'"))
    table_check: Mapped[str] = mapped_column(sa.Text, nullable=False, server_default="")
    # Issue #459: the figure's text alternative in the book: `none`, `drafted` (the vision model's,
    # unconfirmed) or `confirmed` (a person confirmed or wrote it); `alt_drafted` - the system
    # drafted it (for the statement of AI use); who confirmed it last, and when.
    alt_text: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    alt_state: Mapped[str] = mapped_column(sa.Text, nullable=False, server_default="none")
    alt_drafted: Mapped[bool] = mapped_column(sa.Boolean, nullable=False, server_default=sa.false())
    alt_by: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    alt_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
    )
    deleted_at: Mapped[datetime | None] = mapped_column(
        sa.DateTime(timezone=True), nullable=True
    )


class OutlineNodeRecord(Base):
    __tablename__ = "outline_nodes"
    __table_args__ = (
        sa.CheckConstraint(
            "equation_density_level BETWEEN 1 AND 5",
            name="ck_outline_nodes_equation_density_level",
        ),
        sa.CheckConstraint(
            "source_scope IN ('inherit', 'all', 'selected')",
            name="ck_outline_nodes_source_scope",
        ),
        # Partial (not deferrable - Postgres doesn't allow that on an index)
        # so a soft-deleted row can keep occupying its old
        # (project_id, parent_id, order_index) tuple without colliding with
        # whatever live row now sits there. `OutlineRepository`'s
        # move/reorder writes use a temporary negative `order_index` to
        # avoid ever colliding within a single statement, since this
        # constraint can't defer the check to commit time the way a
        # deferrable table constraint could.
        #
        # `postgresql_nulls_not_distinct` (Postgres 15+, the version this
        # project targets - `docker-compose.yml` pins `postgres:16-alpine`)
        # makes two rows with `parent_id IS NULL` (root-level siblings)
        # compare equal on that column instead of Postgres's default "every
        # NULL is distinct from every other NULL" - without it, two root
        # nodes could silently share the same `order_index`, since the
        # *whole* indexed tuple was never considered a duplicate whenever
        # any one column was NULL (issue #67). SQLite has no equivalent
        # syntax and ignores this dialect-specific option entirely, so the
        # collision there is caught by `OutlineService.create` routing an
        # explicit `orderIndex` through the same shift-siblings logic
        # `update` already uses, rather than by this index.
        sa.Index(
            "uq_outline_nodes_project_parent_order",
            "project_id",
            "parent_id",
            "order_index",
            unique=True,
            postgresql_where=sa.text("deleted_at IS NULL"),
            sqlite_where=sa.text("deleted_at IS NULL"),
            postgresql_nulls_not_distinct=True,
        ),
        # `delete_subtree`'s recursive CTE walks descendants by `parent_id`
        # (and any parent delete/cascade scans by it too) - unindexed, that
        # was a full table scan per level (issue #54). Partial on active
        # rows, matching every read path (`list`/`get`/`_assert_live_parent`)
        # which already filters `deleted_at IS NULL`.
        sa.Index(
            "ix_outline_nodes_parent_id_active",
            "parent_id",
            postgresql_where=sa.text("deleted_at IS NULL"),
            sqlite_where=sa.text("deleted_at IS NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, primary_key=True, default=uuid.uuid4)
    project_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid, sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False
    )
    parent_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("outline_nodes.id", ondelete="CASCADE"), nullable=True
    )
    order_index: Mapped[int] = mapped_column(sa.Integer, nullable=False)
    cli_key: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    title: Mapped[str] = mapped_column(sa.Text, nullable=False)
    summary: Mapped[str] = mapped_column(sa.Text, nullable=False, default="", server_default="")
    status: Mapped[NodeStatus] = mapped_column(
        sa.Enum(
            NodeStatus,
            name="node_status",
            values_callable=lambda enum_cls: [member.value for member in enum_cls],
        ),
        nullable=False,
        default=NodeStatus.NOT_STARTED,
        server_default="not_started",
    )
    target_pages: Mapped[float] = mapped_column(sa.Numeric(8, 2), nullable=False)
    word_budget: Mapped[int] = mapped_column(sa.Integer, nullable=False)
    actual_words: Mapped[int] = mapped_column(
        sa.Integer, nullable=False, default=0, server_default="0"
    )
    equation_density_level: Mapped[int] = mapped_column(sa.Integer, nullable=False)
    math_level: Mapped[MathLevel] = mapped_column(
        sa.Enum(
            MathLevel,
            name="math_level",
            values_callable=lambda enum_cls: [member.value for member in enum_cls],
        ),
        nullable=False,
    )
    sub_prompt: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    content_markdown: Mapped[str] = mapped_column(
        sa.Text, nullable=False, default="", server_default=""
    )
    content_latex: Mapped[str] = mapped_column(
        sa.Text, nullable=False, default="", server_default=""
    )
    rag_citations: Mapped[list[dict]] = mapped_column(
        _jsonb(), nullable=False, default=list, server_default="[]"
    )
    reviewer_score: Mapped[float | None] = mapped_column(sa.Numeric, nullable=True)
    reviewer_notes: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    # Issue #182: latest reviewer verdict of this section (see
    # `OutlineNode.review_summary`); NULL = never reviewed.
    review_summary: Mapped[dict | None] = mapped_column(_jsonb(), nullable=True)
    # Deprecated (issue #185): the per-node structure lock was never sent to the
    # engine and nothing reads or writes it any more. Kept in the schema for one
    # release so old pods and rollbacks still find it; drop it with a migration
    # in a later release.
    structure_locked: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, default=True, server_default=sa.true()
    )
    # Issue #113: keep this leaf's content as-is across full runs.
    content_locked: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, default=False, server_default=sa.false()
    )
    # Issue #138. Plain text + CHECK rather than a Postgres enum type: the
    # value set may grow, and `ALTER TYPE ... ADD VALUE` can't run inside the
    # migration's transaction.
    source_scope: Mapped[str] = mapped_column(
        sa.Text, nullable=False, default="inherit", server_default="inherit"
    )
    # Source ids (as strings) this node is restricted to; `[]` unless
    # `source_scope = 'selected'`. JSON rather than a link table: it is only
    # ever read/written as a whole alongside the node, and a detached source
    # is pruned by `SourceService.remove`.
    source_ids: Mapped[list[str]] = mapped_column(
        _jsonb(), nullable=False, default=list, server_default="[]"
    )
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True),
        server_default=sa.func.now(),
        onupdate=sa.func.now(),
        nullable=False,
    )
    # Soft delete: `DELETE /outline/{nodeId}` sets this (recursively, for the
    # whole subtree) instead of issuing a SQL DELETE. NULL = live.
    deleted_at: Mapped[datetime | None] = mapped_column(
        sa.DateTime(timezone=True), nullable=True
    )


class NodeCommentRecord(Base):
    """Margin cards of an outline node (issue #182): comments, suggestions and
    reviewer issues. Soft delete via `deleted_at`. `kind`/`status` are plain
    text + CHECK (not Postgres enums): the value sets will grow."""

    __tablename__ = "node_comments"
    __table_args__ = (
        sa.CheckConstraint(
            "kind IN ('comment', 'suggestion', 'review')", name="ck_node_comments_kind"
        ),
        sa.CheckConstraint(
            "(kind IN ('comment', 'review') AND status IN ('open', 'resolved', 'orphaned'))"
            " OR (kind = 'suggestion' AND status IN ('running', 'pending', 'accepted',"
            " 'rejected', 'failed', 'cancelled'))",
            name="ck_node_comments_kind_status",
        ),
        sa.Index(
            "ix_node_comments_node_id_active",
            "node_id",
            postgresql_where=sa.text("deleted_at IS NULL"),
            sqlite_where=sa.text("deleted_at IS NULL"),
        ),
        sa.Index(
            "ix_node_comments_project_id_active",
            "project_id",
            postgresql_where=sa.text("deleted_at IS NULL"),
            sqlite_where=sa.text("deleted_at IS NULL"),
        ),
        sa.Index("ix_node_comments_thread_id", "thread_id"),
        sa.Index("ix_node_comments_parent_id", "parent_id"),
        # Issue #182 (revision service): at most one revision job runs per
        # node. The DB is the arbiter, so two racing POST .../revisions cannot
        # both start (and, with several API replicas, neither can slip past a
        # per-process check).
        sa.Index(
            "uq_node_comments_running_suggestion",
            "node_id",
            unique=True,
            postgresql_where=sa.text("kind = 'suggestion' AND status = 'running' AND deleted_at IS NULL"),
            sqlite_where=sa.text("kind = 'suggestion' AND status = 'running' AND deleted_at IS NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, primary_key=True, default=uuid.uuid4)
    project_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid, sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False
    )
    node_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid, sa.ForeignKey("outline_nodes.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[str] = mapped_column(sa.Text, nullable=False)
    # NULL for the copilot / the reviewer.
    author_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    anchor: Mapped[dict | None] = mapped_column(_jsonb(), nullable=True)
    status: Mapped[str] = mapped_column(sa.Text, nullable=False)
    # The root row's id (a root row's own id); no FK, so a root can be inserted
    # with `thread_id = id` in one statement.
    thread_id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, nullable=False)
    parent_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("node_comments.id", ondelete="CASCADE"), nullable=True
    )
    body_markdown: Mapped[str] = mapped_column(
        sa.Text, nullable=False, default="", server_default=""
    )
    payload: Mapped[dict] = mapped_column(
        _jsonb(), nullable=False, default=dict, server_default="{}"
    )
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True),
        server_default=sa.func.now(),
        onupdate=sa.func.now(),
        nullable=False,
    )
    deleted_at: Mapped[datetime | None] = mapped_column(
        sa.DateTime(timezone=True), nullable=True
    )
    # Set only by a body edit (`updated_at` moves on any change).
    edited_at: Mapped[datetime | None] = mapped_column(
        sa.DateTime(timezone=True), nullable=True
    )


class NodeReviewRoundRecord(Base):
    """One revision round of a section (issue #310), imported from the engine's
    `section_revisions/<key>.json`: the text before and after the round, the
    reviewer issues it answered with their outcome, the serious problems it
    introduced and the word-level hunks `before` -> `after`. A run that reviews
    the section again replaces its rows (the old ones soft-deleted)."""

    __tablename__ = "node_review_rounds"
    __table_args__ = (
        # One live row per round of a node: two imports racing cannot both add it.
        sa.Index(
            "uq_node_review_rounds_node_round_active",
            "node_id",
            "round",
            unique=True,
            postgresql_where=sa.text("deleted_at IS NULL"),
            sqlite_where=sa.text("deleted_at IS NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, primary_key=True, default=uuid.uuid4)
    project_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid, sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False
    )
    node_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid, sa.ForeignKey("outline_nodes.id", ondelete="CASCADE"), nullable=False
    )
    run_id: Mapped[uuid.UUID | None] = mapped_column(sa.Uuid, nullable=True)
    round: Mapped[int] = mapped_column(sa.Integer, nullable=False)
    before_markdown: Mapped[str] = mapped_column(sa.Text, nullable=False, default="", server_default="")
    after_markdown: Mapped[str] = mapped_column(sa.Text, nullable=False, default="", server_default="")
    summary: Mapped[str] = mapped_column(sa.Text, nullable=False, default="", server_default="")
    issues: Mapped[list] = mapped_column(_jsonb(), nullable=False, default=list, server_default="[]")
    new_issues: Mapped[list] = mapped_column(_jsonb(), nullable=False, default=list, server_default="[]")
    hunks: Mapped[list] = mapped_column(_jsonb(), nullable=False, default=list, server_default="[]")
    # False: the engine undid the round (issue #319) - the text stayed `before_markdown`.
    kept: Mapped[bool] = mapped_column(sa.Boolean, nullable=False, default=True, server_default=sa.true())
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
    )
    deleted_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True), nullable=True)


class SectionVersionRecord(Base):
    """One text a section held (issue #364, `api.application.section_history`):
    written by a run's import, a person's save (autosaves of one editing session
    update one row), an accepted suggestion or a restore, or the text the section
    had before its first recorded change (`earlier`)."""

    __tablename__ = "section_versions"
    __table_args__ = (
        sa.CheckConstraint(
            "kind IN ('earlier', 'run', 'edit', 'suggestion', 'restore')",
            name="ck_section_versions_kind",
        ),
        sa.Index(
            "ix_section_versions_node_created",
            "node_id",
            "created_at",
            postgresql_where=sa.text("deleted_at IS NULL"),
            sqlite_where=sa.text("deleted_at IS NULL"),
        ),
        # Issue #384: a project's record reads all its sections' versions at once.
        sa.Index(
            "ix_section_versions_project_live",
            "project_id",
            postgresql_where=sa.text("deleted_at IS NULL"),
            sqlite_where=sa.text("deleted_at IS NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, primary_key=True, default=uuid.uuid4)
    project_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid, sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False
    )
    node_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid, sa.ForeignKey("outline_nodes.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[str] = mapped_column(sa.Text, nullable=False)
    content_markdown: Mapped[str] = mapped_column(sa.Text, nullable=False)
    author_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    run_id: Mapped[uuid.UUID | None] = mapped_column(sa.Uuid, nullable=True)
    suggestion_id: Mapped[uuid.UUID | None] = mapped_column(sa.Uuid, nullable=True)
    restored_from: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    edit_session: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
    )
    deleted_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True), nullable=True)


class ChapterDigestRecord(Base):
    """A chapter's summary and key terms (issue #449, `api.application.digests`): one
    live row per chapter (a top-level outline node). `origin` says who wrote the text
    as it stands: `system` (a run's draft, untouched) or `person`. Soft delete."""

    __tablename__ = "chapter_digests"
    __table_args__ = (
        sa.CheckConstraint("origin IN ('system', 'person')", name="ck_chapter_digests_origin"),
        sa.Index(
            "uq_chapter_digests_node_live",
            "node_id",
            unique=True,
            postgresql_where=sa.text("deleted_at IS NULL"),
            sqlite_where=sa.text("deleted_at IS NULL"),
        ),
        sa.Index(
            "ix_chapter_digests_project_live",
            "project_id",
            postgresql_where=sa.text("deleted_at IS NULL"),
            sqlite_where=sa.text("deleted_at IS NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, primary_key=True, default=uuid.uuid4)
    project_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid, sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False
    )
    node_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid, sa.ForeignKey("outline_nodes.id", ondelete="CASCADE"), nullable=False
    )
    summary: Mapped[str] = mapped_column(sa.Text, nullable=False, default="", server_default="")
    # [{term, definition, nodeId|null, support?}]: `nodeId` the section the term points to.
    terms: Mapped[list[dict]] = mapped_column(_jsonb(), nullable=False, default=list, server_default="[]")
    origin: Mapped[str] = mapped_column(sa.Text, nullable=False, default="system", server_default="system")
    edited_by: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    edited_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True), nullable=True)
    # `engine.digest.basis_hash` of the chapter's text the digest was drafted from.
    basis: Mapped[str] = mapped_column(sa.Text, nullable=False, default="", server_default="")
    # The engine's record of the draft: per kind drafted/kept counts and why the rest was dropped.
    checks: Mapped[dict] = mapped_column(_jsonb(), nullable=False, default=dict, server_default="{}")
    run_id: Mapped[uuid.UUID | None] = mapped_column(sa.Uuid, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), server_default=sa.func.now(), onupdate=sa.func.now(), nullable=False
    )
    deleted_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True), nullable=True)


class ChapterDigestVersionRecord(Base):
    """One text a chapter digest held (issue #449): a run's draft (`run`), a person's
    save (`edit`; the saves of one editing session update one row) or a `restore`."""

    __tablename__ = "chapter_digest_versions"
    __table_args__ = (
        sa.CheckConstraint("kind IN ('run', 'edit', 'restore')", name="ck_chapter_digest_versions_kind"),
        sa.CheckConstraint("origin IN ('system', 'person')", name="ck_chapter_digest_versions_origin"),
        sa.Index("ix_chapter_digest_versions_digest_created", "digest_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, primary_key=True, default=uuid.uuid4)
    digest_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid, sa.ForeignKey("chapter_digests.id", ondelete="CASCADE"), nullable=False
    )
    project_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid, sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[str] = mapped_column(sa.Text, nullable=False)
    origin: Mapped[str] = mapped_column(sa.Text, nullable=False)
    summary: Mapped[str] = mapped_column(sa.Text, nullable=False, default="", server_default="")
    terms: Mapped[list[dict]] = mapped_column(_jsonb(), nullable=False, default=list, server_default="[]")
    author_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    run_id: Mapped[uuid.UUID | None] = mapped_column(sa.Uuid, nullable=True)
    edit_session: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    # A run's draft: what it was drafted from and what the engine kept (restored with it).
    basis: Mapped[str] = mapped_column(sa.Text, nullable=False, default="", server_default="")
    checks: Mapped[dict] = mapped_column(_jsonb(), nullable=False, default=dict, server_default="{}")
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
    )


class RevisionJobRecord(Base):
    """Liveness of one in-process revision job (issue #182): the suggestion row
    `comment_id` is `running` while an API process owns the job. `owner` is that
    process's instance id; it refreshes `heartbeat_at` every few seconds and a
    sweeper (any replica) fails `running` suggestions whose heartbeat went stale
    (`interrupted`). `cancel_requested` is the cross-replica cancel signal."""

    __tablename__ = "revision_jobs"

    comment_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid, sa.ForeignKey("node_comments.id", ondelete="CASCADE"), primary_key=True
    )
    owner: Mapped[str] = mapped_column(sa.Text, nullable=False)
    heartbeat_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), nullable=False)
    cancel_requested: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, default=False, server_default=sa.false()
    )
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
    )


class RevisionEventRecord(Base):
    """Progress events of a revision job (the engine's `retrieve` / `revise` /
    `diff` stages), tailed by `GET /suggestions/{id}/events/stream`. Written
    only by the owning process, so `seq` (1-based, per suggestion) needs no
    allocation race handling."""

    __tablename__ = "revision_events"
    __table_args__ = (
        sa.UniqueConstraint("comment_id", "seq", name="uq_revision_events_comment_id_seq"),
    )

    id: Mapped[int] = mapped_column(
        sa.BigInteger().with_variant(sa.Integer(), "sqlite"),
        primary_key=True,
        autoincrement=True,
    )
    comment_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid, sa.ForeignKey("node_comments.id", ondelete="CASCADE"), nullable=False
    )
    seq: Mapped[int] = mapped_column(sa.Integer, nullable=False)
    ts: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), nullable=False)
    level: Mapped[str] = mapped_column(sa.Text, nullable=False)
    stage: Mapped[str] = mapped_column(sa.Text, nullable=False)
    message: Mapped[str] = mapped_column(sa.Text, nullable=False)
    payload: Mapped[dict | None] = mapped_column(_jsonb(), nullable=True)


class RunRecord(Base):
    __tablename__ = "runs"
    __table_args__ = (
        # The queue claim query (`SqlAlchemyRunQueue.claim`) and the "does
        # this project already have an active run" check
        # (`RunRepository.get_active_for_project`, still used by the outline
        # structural-edit guard and project delete - see `uq_runs_project_
        # running` below for why queueing itself no longer reads this) both
        # filter on this; partial so the index stays small as terminal runs
        # accumulate.
        sa.Index(
            "ix_runs_status_active",
            "status",
            postgresql_where=sa.text("status IN ('queued', 'running')"),
            sqlite_where=sa.text("status IN ('queued', 'running')"),
        ),
        # Issue #134: backstop for "one *running* run per project" under
        # concurrent claims - `SqlAlchemyRunQueue.claim`'s own
        # NOT-EXISTS-gated `SELECT ... FOR UPDATE SKIP LOCKED` can still let
        # two slots pass the gate for two queued runs of the same project in
        # the same instant; the second `UPDATE ... SET status='running'`
        # then violates this index and `claim` catches the resulting
        # `IntegrityError` and returns `None` for that slot. Unlike its
        # predecessor `uq_runs_project_active`, this only constrains
        # `running` rows - a project may hold several `queued` rows at once
        # (`MAX_QUEUED_RUNS_PER_PROJECT`), enforced by `queue_admission_
        # blocker` in `api/application/runs.py`, not by a unique index.
        sa.Index(
            "uq_runs_project_running",
            "project_id",
            unique=True,
            postgresql_where=sa.text("status = 'running'"),
            sqlite_where=sa.text("status = 'running'"),
        ),
        # `SqlAlchemyRunRepository.list` (the full run-history list, not
        # just active runs) filters on `project_id` and orders by
        # `queued_at DESC` - `uq_runs_project_active` above is partial to
        # active rows only, so it can't serve this. Composite + the DESC
        # ordering it's already read in avoids both a scan and a separate
        # sort (issue #54).
        sa.Index("ix_runs_project_id_queued_at", "project_id", sa.text("queued_at DESC")),
        # `sweep_stale_work_dirs`'s `list_stale_work_dirs` groups over every
        # `runs` row by `work_dir` and filters on `max(finished_at) <
        # cutoff` every worker poll cycle - partial on terminal rows, the
        # only ones that ever carry a `finished_at` at all.
        sa.Index(
            "ix_runs_finished_at_terminal",
            "finished_at",
            postgresql_where=sa.text("status IN ('succeeded', 'failed', 'cancelled')"),
            sqlite_where=sa.text("status IN ('succeeded', 'failed', 'cancelled')"),
        ),
        # `RunRepository.list_by_work_dir` (issue #124: `RunService.retry`'s
        # succeeded-sibling guard) filters on equality here every retry
        # attempt - unindexed otherwise, since `ix_runs_finished_at_terminal`
        # above is keyed on `finished_at`, not `work_dir`.
        sa.Index("ix_runs_work_dir", "work_dir"),
    )

    id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, primary_key=True, default=uuid.uuid4)
    project_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid, sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[RunKind] = mapped_column(
        sa.Enum(
            RunKind,
            name="run_kind",
            values_callable=lambda enum_cls: [member.value for member in enum_cls],
        ),
        nullable=False,
    )
    base_run_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("runs.id", ondelete="SET NULL"), nullable=True
    )
    target_node_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("outline_nodes.id", ondelete="SET NULL"), nullable=True
    )
    target_node_previous_status: Mapped[NodeStatus | None] = mapped_column(
        sa.Enum(
            NodeStatus,
            name="node_status",
            values_callable=lambda enum_cls: [member.value for member in enum_cls],
        ),
        nullable=True,
    )
    status: Mapped[RunStatus] = mapped_column(
        sa.Enum(
            RunStatus,
            name="run_status",
            values_callable=lambda enum_cls: [member.value for member in enum_cls],
        ),
        nullable=False,
        default=RunStatus.queued,
        server_default="queued",
    )
    options: Mapped[dict] = mapped_column(
        _jsonb(), nullable=False, default=dict, server_default="{}"
    )
    work_dir: Mapped[str] = mapped_column(sa.Text, nullable=False)
    exit_code: Mapped[int | None] = mapped_column(sa.Integer, nullable=True)
    error: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    error_detail: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    cancel_requested: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, default=False, server_default=sa.false()
    )
    locked_by: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    heartbeat_at: Mapped[datetime | None] = mapped_column(
        sa.DateTime(timezone=True), nullable=True
    )
    attempts: Mapped[int] = mapped_column(
        sa.Integer, nullable=False, default=0, server_default="0"
    )
    queued_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
    )
    started_at: Mapped[datetime | None] = mapped_column(
        sa.DateTime(timezone=True), nullable=True
    )
    finished_at: Mapped[datetime | None] = mapped_column(
        sa.DateTime(timezone=True), nullable=True
    )
    total_tokens: Mapped[int | None] = mapped_column(sa.Integer, nullable=True)
    total_cost_usd: Mapped[float | None] = mapped_column(sa.Numeric, nullable=True)
    # Nullable for the same reason as `projects.owner_id`: legacy runs
    # predate this column, and the triggering user's account may later be
    # removed - "Started by -" in the UI either way.
    started_by: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )


class RunArtifactRecord(Base):
    __tablename__ = "run_artifacts"
    __table_args__ = (
        sa.UniqueConstraint("run_id", "relative_path", name="uq_run_artifacts_run_id_path"),
        sa.Index("ix_run_artifacts_run_id", "run_id"),
        # `SqlAlchemyFileRepository.is_referenced` also checks this table by
        # `file_id` on every `DELETE /files/{id}` (issue #54) - unindexed
        # like `project_sources.file_id` was.
        sa.Index("ix_run_artifacts_file_id", "file_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, primary_key=True, default=uuid.uuid4)
    run_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid, sa.ForeignKey("runs.id", ondelete="CASCADE"), nullable=False
    )
    file_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid, sa.ForeignKey("files.id", ondelete="RESTRICT"), nullable=False
    )
    kind: Mapped[ArtifactKind] = mapped_column(
        sa.Enum(
            ArtifactKind,
            name="artifact_kind",
            values_callable=lambda enum_cls: [member.value for member in enum_cls],
        ),
        nullable=False,
    )
    relative_path: Mapped[str] = mapped_column(sa.Text, nullable=False)


class RunEventRecord(Base):
    __tablename__ = "run_events"
    __table_args__ = (
        sa.UniqueConstraint("run_id", "seq", name="uq_run_events_run_id_seq"),
        sa.Index("ix_run_events_run_id", "run_id"),
    )

    # `BigInteger` primary keys don't get SQLite's "INTEGER PRIMARY KEY"
    # rowid-alias autoincrement behavior (only a plain `Integer` column
    # does), so the sqlite test suite needs the `Integer` variant to get a
    # server-assigned id back at all; Postgres keeps the real `bigserial`.
    id: Mapped[int] = mapped_column(
        sa.BigInteger().with_variant(sa.Integer(), "sqlite"),
        primary_key=True,
        autoincrement=True,
    )
    run_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid, sa.ForeignKey("runs.id", ondelete="CASCADE"), nullable=False
    )
    seq: Mapped[int] = mapped_column(sa.Integer, nullable=False)
    ts: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), nullable=False)
    level: Mapped[str] = mapped_column(sa.Text, nullable=False)
    stage: Mapped[str] = mapped_column(sa.Text, nullable=False)
    message: Mapped[str] = mapped_column(sa.Text, nullable=False)
    payload: Mapped[dict | None] = mapped_column(_jsonb(), nullable=True)


class BookIndexStateRecord(Base):
    """Search in the book (issue #292): how far a project's passage index has
    caught up with its outline. One row per indexed project, written only by
    the worker's book-index loop (`api.application.book_search.BookIndexer`,
    one replica at a time under an advisory lock).

    `indexed_through` is the newest outline row (`max(outline_nodes.updated_at)`,
    deleted ones included) the passages were built from; `checked_at` when that
    was done; `dirty_since` when the loop first saw the index behind (the max
    delay counts from it); `bare_sections` the sections with text but no
    passage (`{node_id: section_digest}`: only headings, a rule, ...), indexed
    as they are; `version` grows whenever the passages or vectors change (the API
    caches a project's index per version). `embedded_model`: every passage has
    a vector of this model (None: embedding is due). `embed_note` says why vectors are
    missing (`no_key`, `failed`), `retry_at` when embedding is tried next,
    `failures` consecutive embedding failures (the backoff)."""

    __tablename__ = "book_index_state"

    project_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid, sa.ForeignKey("projects.id", ondelete="CASCADE"), primary_key=True
    )
    indexed_through: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True), nullable=True)
    checked_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True), nullable=True)
    dirty_since: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True), nullable=True)
    bare_sections: Mapped[dict[str, str]] = mapped_column(
        _jsonb(), nullable=False, default=dict, server_default="{}"
    )
    version: Mapped[int] = mapped_column(sa.Integer, nullable=False, default=0, server_default="0")
    embedded_model: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    embed_note: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    failures: Mapped[int] = mapped_column(sa.Integer, nullable=False, default=0, server_default="0")
    retry_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True), nullable=True)


class BookPassageRecord(Base):
    """One passage of a section (`engine.retrieval.book.Passage`): derived data,
    rebuilt from `outline_nodes.content_markdown` whenever the section changes
    (and deleted with it - the section itself is soft-deleted, its index is not
    user data). `start`/`end` are code-point offsets into the content the
    passage was cut from; `raw` is that slice, so a hit can be found again in
    content edited since; `tokens` are the word index's (space-separated);
    `digest` keys its vector; `node_digest` identifies the section text, titles
    and language it was built from."""

    __tablename__ = "book_passages"
    __table_args__ = (
        sa.Index("ix_book_passages_project_node", "project_id", "node_id"),
        sa.Index("ix_book_passages_project_digest", "project_id", "digest"),
    )

    id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, primary_key=True, default=uuid.uuid4)
    project_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid, sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False
    )
    node_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid, sa.ForeignKey("outline_nodes.id", ondelete="CASCADE"), nullable=False
    )
    position: Mapped[int] = mapped_column(sa.Integer, nullable=False)
    start: Mapped[int] = mapped_column(sa.Integer, nullable=False)
    end: Mapped[int] = mapped_column(sa.Integer, nullable=False)
    kind: Mapped[str] = mapped_column(sa.Text, nullable=False)
    heading: Mapped[list[str]] = mapped_column(_jsonb(), nullable=False, default=list)
    text: Mapped[str] = mapped_column(sa.Text, nullable=False)
    raw: Mapped[str] = mapped_column(sa.Text, nullable=False)
    tokens: Mapped[str] = mapped_column(sa.Text, nullable=False)
    digest: Mapped[str] = mapped_column(sa.Text, nullable=False)
    node_digest: Mapped[str] = mapped_column(sa.Text, nullable=False)


class BookPassageVectorRecord(Base):
    """A passage's embedding, by the digest of its indexed text, so a passage
    that did not change (or moved) is never embedded again. float16, `dims`
    components, normalised."""

    __tablename__ = "book_passage_vectors"

    project_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid, sa.ForeignKey("projects.id", ondelete="CASCADE"), primary_key=True
    )
    model: Mapped[str] = mapped_column(sa.Text, primary_key=True)
    digest: Mapped[str] = mapped_column(sa.Text, primary_key=True)
    dims: Mapped[int] = mapped_column(sa.Integer, nullable=False)
    vector: Mapped[bytes] = mapped_column(sa.LargeBinary, nullable=False)


ACCESS_REQUEST_NEW_SQL = "status = 'new'"


class AccessRequestRecord(Base):
    """A request for an account from the public page (issue #355). At most one `new` row per
    address; `approved` rows stay (the account came from them), `new` and `dismissed` ones an
    administrator may delete for good (the person never became a user)."""

    __tablename__ = "access_requests"
    __table_args__ = (
        sa.CheckConstraint("status IN ('new', 'approved', 'dismissed')", name="ck_access_requests_status"),
        sa.CheckConstraint(
            "(status = 'new') = (decided_at IS NULL)", name="ck_access_requests_decided"
        ),
        sa.Index(
            "uq_access_requests_new_email",
            "email",
            unique=True,
            postgresql_where=sa.text(ACCESS_REQUEST_NEW_SQL),
            sqlite_where=sa.text(ACCESS_REQUEST_NEW_SQL),
        ),
        sa.Index("ix_access_requests_created_at", "created_at"),
        sa.Index(
            "ix_access_requests_new_source",
            "source",
            postgresql_where=sa.text(ACCESS_REQUEST_NEW_SQL),
            sqlite_where=sa.text(ACCESS_REQUEST_NEW_SQL),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, primary_key=True, default=uuid.uuid4)
    email: Mapped[str] = mapped_column(sa.Text, nullable=False)
    display_name: Mapped[str] = mapped_column(sa.Text, nullable=False)
    note: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    status: Mapped[str] = mapped_column(sa.Text, nullable=False, default="new")
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
    )
    decided_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True), nullable=True)
    decided_by: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    # A keyed hash of the sender's network (`api.application.access_requests.source_key`).
    source: Mapped[str | None] = mapped_column(sa.Text, nullable=True)


NOTIFICATION_KINDS_SQL = (
    "kind IN ('run_succeeded', 'run_failed', 'member_added', 'role_changed', 'member_removed', "
    "'comment_reply', 'section_comment', 'suggestion_pending', 'invite_accepted')"
)


_NOTIFICATION_SUBJECTS = ("project_id", "actor_id", "node_id", "comment_id", "run_id")


class NotificationRecord(Base):
    """Something a user should learn in the app (issue #383): one row per recipient. The ids
    name what it is about; whether the recipient may still see it is decided when it is read
    (`api.application.notifications.visible`), so a subject that is gone (`SET NULL`) or a
    project the recipient left hides it. Rows older than `NOTIFICATIONS_KEEP_DAYS`, and beyond
    a recipient's newest `NOTIFICATIONS_PER_USER`, are deleted for good."""

    __tablename__ = "notifications"
    __table_args__ = (
        sa.CheckConstraint(NOTIFICATION_KINDS_SQL, name="ck_notifications_kind"),
        sa.Index("ix_notifications_user_created", "user_id", "created_at"),
        sa.Index("ix_notifications_created_at", "created_at"),
        # Deleting a project, section, comment, run or account sets these to NULL.
        *(sa.Index(f"ix_notifications_{column}", column) for column in _NOTIFICATION_SUBJECTS),
    )

    id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[str] = mapped_column(sa.Text, nullable=False)
    project_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("projects.id", ondelete="SET NULL"), nullable=True
    )
    actor_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    node_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("outline_nodes.id", ondelete="SET NULL"), nullable=True
    )
    comment_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("node_comments.id", ondelete="SET NULL"), nullable=True
    )
    run_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("runs.id", ondelete="SET NULL"), nullable=True
    )
    payload: Mapped[dict] = mapped_column(
        _jsonb(), nullable=False, default=dict, server_default=sa.text("'{}'")
    )
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
    )
    read_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True), nullable=True)


class LibraryEntryRecord(Base):
    """An imported reference-library entry no source is yet (issue #375, `LibraryEntry`).
    Soft-deleted when removed or when a file is attached (`source_id` then names the source)."""

    __tablename__ = "library_entries"
    __table_args__ = (
        sa.Index(
            "ix_library_entries_project_live",
            "project_id",
            postgresql_where=sa.text("deleted_at IS NULL"),
            sqlite_where=sa.text("deleted_at IS NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(sa.Uuid, primary_key=True, default=uuid.uuid4)
    project_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid, sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False
    )
    record: Mapped[dict] = mapped_column(_jsonb(), nullable=False)
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    source_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid, sa.ForeignKey("project_sources.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
    )
    deleted_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True), nullable=True)
