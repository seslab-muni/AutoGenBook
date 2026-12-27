from __future__ import annotations

import uuid
from datetime import datetime
from pathlib import Path
from typing import Literal

from pydantic import ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from api.application.runs import retry_blocker
from api.domain.models import ArtifactKind
from api.domain.models import File as FileDomain
from api.domain.models import Run as RunDomain
from api.domain.models import RunArtifact as RunArtifactDomain
from api.domain.models import RunEvent as RunEventDomain
from api.domain.models import RunKind, RunStatus
from api.presentation.schemas.common import BaseSchema, NonBlankStr


class RunOptionsIn(BaseSchema):
    """Request body of `POST /projects/{id}/runs`. `output_format` defaults
    to the project's own `output_format` when omitted (resolved by
    `RunService.create`'s caller, not here).

    `resume`, `exportTexOnly` and `rebuildKb` are deliberately not exposed
    here (issue #60): they only have meaningful semantics on a
    `regenerate_section`/`export` run resuming an existing work directory,
    which `RunService.regenerate_node`/`export` already set on the run's
    `RunOptions` themselves via `dataclasses.replace(base_run.options, ...)`.
    A fresh `full` run always starts a brand-new work directory, so
    `resume=True` would resume nothing, `exportTexOnly=True` has no base
    Markdown to skip regenerating, and `rebuildKb` has no pre-existing index
    to force a rebuild of. Resuming a `failed`/`cancelled` `full` run's own
    work directory (issue #124) goes through `POST /runs/{id}/retry`
    instead, which sets `resume=True` on the new run itself - there is no
    way to request it through this body."""

    model_config = ConfigDict(extra="forbid")

    outline: Literal["project", "generate"] = "project"
    output_format: Literal["markdown", "latex", "pdf", "docx"] | None = None
    allow_subdivision: bool = True
    enable_web_rag: bool = False
    audit_book: bool = False
    audit_book_mode: Literal["off", "warn", "strict"] = "warn"
    legacy_tex: bool = False
    fail_fast_schema: bool = False
    # Issue #113: clear every content lock of the project as part of queueing
    # this run, atomically after all validation/admission checks - the
    # "Unlock all and regenerate everything" shortcut. Not a run option (not
    # echoed back on `Run.options`); it's a one-off side effect of this request.
    unlock_all: bool = False
    # Issue #128: `None`/omitted means "use the project's own `llmModel`" - resolved by
    # `RunService.create` and persisted on the run's own `options`, so a project-level model
    # change afterward never retroactively changes what an already-queued/running run reports.
    llm_model: NonBlankStr | None = None


class RegenerateRequestIn(BaseSchema):
    """Request body of `POST /projects/{id}/outline/{nodeId}/regenerate`."""

    model_config = ConfigDict(extra="forbid")

    prompt_modifier: str | None = None


class CitationCheckRequestIn(BaseSchema):
    """Request body of `POST /projects/{id}/citation-checks` (issue #386): the
    section or chapter to check; null = the whole book."""

    model_config = ConfigDict(extra="forbid")

    node_id: uuid.UUID | None = None


class ExportRequestIn(BaseSchema):
    """Request body of `POST /runs/{id}/exports`."""

    model_config = ConfigDict(extra="forbid")

    format: Literal["latex", "pdf", "docx"]


class RunOptionsOut(BaseSchema):
    outline: Literal["project", "generate"]
    output_format: Literal["markdown", "latex", "pdf", "docx"]
    allow_subdivision: bool
    enable_web_rag: bool
    audit_book: bool
    audit_book_mode: Literal["off", "warn", "strict"]
    legacy_tex: bool
    rebuild_kb: bool
    fail_fast_schema: bool
    resume: bool
    export_tex_only: bool
    prompt_modifier: str | None = None
    # Always a concrete model id (issue #128) - `RunService`'s read paths (`get`/`list`) backfill
    # it from the project/deployment default for a run row persisted before this field existed,
    # so this is never `null` on the wire even for a legacy run.
    llm_model: str
    # Issue #176: the CSL style the run renders citations in; null = the
    # engine's default for the book's language.
    citation_style: str | None = None
    # Issue #249: the project's "Extended reviews" at run creation.
    extended_reviews: bool = False
    # Issue #386, `citation_check` runs: the sections checked (cli keys; empty = the whole book).
    check_keys: list[str] = Field(default_factory=list)
    # Issue #384: the project's statement of AI use at run creation (export runs write it).
    ai_statement: bool = False
    # Issue #449: the project's chapter digests at run creation; `digest` runs: the chapters drafted
    # (cli keys; empty = every chapter with text).
    digests: bool = False
    digest_keys: list[str] = Field(default_factory=list)
    # Issue #459, `alt_text` runs: the figures drafted (keys).
    figure_keys: list[str] = Field(default_factory=list)


class Run(BaseSchema):
    id: uuid.UUID
    project_id: uuid.UUID
    kind: RunKind
    status: RunStatus
    options: RunOptionsOut
    base_run_id: uuid.UUID | None
    target_node_id: uuid.UUID | None
    exit_code: int | None
    # A user-facing message: for an LLM endpoint failure, "Generation with
    # model X failed: <reason>. <hint>." (the model is the run's own
    # `options.llmModel`); otherwise the CLI's own text. The failure toast
    # shows this and points at the run detail page.
    error: str | None
    # The CLI's original error text when `error` was rewritten from it,
    # `null` otherwise. The run detail page shows it under `error` as the
    # "original error"; the toast never does.
    error_detail: str | None = None
    total_tokens: int | None
    total_cost_usd: float | None
    queued_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    # `False` once the work directory has been swept by
    # `api.application.runs.sweep_stale_work_dirs` (`RUNS_RETENTION_DAYS`
    # after the run finished) - a `regenerate`/`export` run (issue #11) can
    # no longer reuse this run as its base.
    resumable: bool
    # `True` iff `POST /runs/{id}/retry` would pass its *intrinsic*
    # preconditions (`kind == full`, `status` in `{failed, cancelled}`,
    # work dir + `structure_graph.json` both present) - shares its
    # definition with the endpoint via `retry_blocker` so the two can't
    # drift apart (issue #124). Deliberately excludes the endpoint's other,
    # transient/project-level guards (another active run, outline drift, a
    # succeeded sibling on the same work dir) - those still 409 with a
    # user-facing message, the same contract `resumable` already has for
    # export/regenerate.
    retryable: bool
    # 1-based position among the project's other `queued` runs; `null` once
    # this run is `running` or terminal (issue #134). Populated by the
    # router from `RunService.queue_position`, not derived here - unlike
    # `resumable`/`retryable` this depends on sibling rows, not anything
    # `run_to_schema` can compute from `run` alone.
    queue_position: int | None = None
    started_by_id: uuid.UUID | None = None
    started_by_name: str | None = None


class RunEvent(BaseSchema):
    seq: int
    ts: datetime
    level: str
    stage: str
    message: str
    payload: dict | None = None


class RunEventPage(BaseSchema):
    """`GET /runs/{id}/events`'s response envelope. Deliberately not `Page`:
    this endpoint pages by `seq` (a monotonically increasing cursor), not by
    row position, so `Page.offset` echoing `afterSeq` misrepresented a
    sequence cursor as a row offset (issue #61)."""

    items: list[RunEvent]
    total: int
    limit: int
    after_seq: int


def _resumable_and_retryable(run: RunDomain) -> tuple[bool, bool]:
    return Path(run.work_dir).is_dir(), retry_blocker(run) is None


async def run_to_schema(run: RunDomain, *, queue_position: int | None = None) -> Run:
    # Off the event loop (issue #55): `Path.is_dir()` is a `stat(2)` against
    # the shared `runs_data` volume, done once per run in a list response -
    # cheap on a healthy local disk, but still a blocking syscall issued
    # directly on the loop for every row instead of handed to the
    # threadpool the way every other filesystem touch in this codebase is.
    # One threadpool hop computes both `resumable` and `retryable` (issue
    # #124) rather than two - `retry_blocker` re-derives its own `is_dir()`
    # internally, but that's a second syscall inside the same dispatched
    # call, not a second thread-pool round trip.
    resumable, retryable = await run_in_threadpool(_resumable_and_retryable, run)
    return Run(
        id=run.id,
        project_id=run.project_id,
        kind=run.kind,
        status=run.status,
        options=RunOptionsOut.model_validate(run.options),
        base_run_id=run.base_run_id,
        target_node_id=run.target_node_id,
        exit_code=run.exit_code,
        error=run.error,
        error_detail=run.error_detail,
        total_tokens=run.total_tokens,
        total_cost_usd=run.total_cost_usd,
        queued_at=run.queued_at,
        started_at=run.started_at,
        finished_at=run.finished_at,
        resumable=resumable,
        retryable=retryable,
        queue_position=queue_position,
        started_by_id=run.started_by,
        started_by_name=run.started_by_name,
    )


def event_to_schema(event: RunEventDomain) -> RunEvent:
    return RunEvent(
        seq=event.seq,
        ts=event.ts,
        level=event.level,
        stage=event.stage,
        message=event.message,
        payload=event.payload,
    )


class RunArtifact(BaseSchema):
    kind: ArtifactKind
    relative_path: str
    file_id: uuid.UUID
    filename: str
    size_bytes: int
    content_type: str


def artifact_to_schema(artifact: RunArtifactDomain, file: FileDomain) -> RunArtifact:
    return RunArtifact(
        kind=artifact.kind,
        relative_path=artifact.relative_path,
        file_id=file.id,
        filename=file.filename,
        size_bytes=file.size_bytes,
        content_type=file.content_type,
    )


class RunArtifactSummary(BaseSchema):
    """`GET /runs/{id}/artifacts/summary` (issue #129 review, fix 6): every
    `ArtifactKind` this run has at least one artifact for, with its total
    count - kept as a separate endpoint rather than a field bolted onto the
    generic `Page[RunArtifact]` envelope every other list endpoint shares."""

    counts_by_kind: dict[ArtifactKind, int]


def artifact_counts_to_schema(counts: dict[ArtifactKind, int]) -> RunArtifactSummary:
    return RunArtifactSummary(counts_by_kind=counts)
