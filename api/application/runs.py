"""`RunService` is the API-side surface (create/list/get/cancel/events) that
`api.presentation.routers.runs` calls into. `GenerationService` is the
worker-side counterpart (`api/worker/__main__.py`) that actually prepares a
work directory, drives the CLI subprocess, and persists its outcome - the two
never run in the same process.
"""

from __future__ import annotations

import asyncio
import os
import hashlib
import json
import logging
import queue
import re
import shutil
import threading
import uuid
from collections.abc import Awaitable, Callable, Coroutine
from dataclasses import asdict as dataclass_asdict
from dataclasses import replace as dataclass_replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal, TypeVar

from starlette.concurrency import run_in_threadpool

from api.application import graph_import
from api.application.figures import stage_figures
from api.application.book_spec import (
    SpecRenderer,
    render_outline,
    StructureBuilder,
    sync_kb_scopes_into_graph,
    LOCKED_SECTIONS_DIRNAME,
    locked_section_files,
    sync_content_locks_into_graph,
)
from api.core.errors import Conflict, NotFound, ValidationFailed
from api.application.run_errors import describe_cli_failure
from api.application.model_choice import (
    ModelChoice,
    choose_model,
    model_unavailable_message,
    offered_models,
    refused_models,
    switch_message,
)
from engine.llm.provider_errors import scrub as scrub_provider_text
from api.application.revision_apply import content_hash
from api.core.secrets import LlmKeyCipher, LlmKeyDecryptError
from api.application.access import ROLE_CAPABILITIES, Capability
from api.application.notifications import Notifier
from api.application.provenance import ProvenanceRepository, build_record
from api.core.settings import Settings, default_llm_model
from api.domain.models import (
    ArtifactKind,
    File,
    NodeStatus,
    OutlineNode,
    Project,
    Run,
    RunArtifact,
    RunEvent,
    RunKind,
    RunOptions,
    RunStatus,
    Source,
    LIGHT_RUN_KINDS,
    attempts_left,
)
from api.application.alt_texts import alt_basis, import_alts, placed_in, printable, write_alts_file
from api.application.digests import (
    DigestRepository, chapter_sections, digest_facts, digest_hash, digest_protected, import_digests,
    stale_protected, write_digests_file,
)
from api.application.digests import language_of as digest_language
from api.domain.outline import OutlineTree, assign_positions, build_tree
from api.domain.ports import (
    AccessRepository,
    CommentRepository,
    FileRepository,
    FileStorage,
    ModelCatalog,
    OutlineRepository,
    ProjectRepository,
    RunArtifactRepository,
    RunEventRepository,
    RunQueue,
    RunRepository,
    SourceFigureRepository,
    SourceRepository,
    UserRepository,
)
from api.infrastructure.cli import artifacts, book_command, subprocess_runner
from engine.bibliography.sidecar import SIDECAR_NAME, write_sidecar

logger = logging.getLogger("api.application.runs")

# How many events the drain loop batches per DB write / how often (seconds)
# it polls for new events and cancellation while a subprocess is running.
_EVENT_BATCH_SIZE = 50
_DRAIN_POLL_INTERVAL_S = 1.0
# A claimed run's lease is renewed this many times per `WORKER_STALE_S`, from
# the claim to the outcome (issue #197), so one missed or slow renewal never
# lets `requeue_stale` take a live run away.
_LEASE_RENEWALS_PER_STALE_PERIOD = 10

# Renews a run's lease (`RunQueue.heartbeat(run_id, worker_id)`) on a
# database connection of its own: it runs beside the run's own work, which
# holds the run's session (`api.worker`).
LeaseRenewer = Callable[[uuid.UUID, str | None], Awaitable[bool]]
_T = TypeVar("_T")


class _Interrupted(Exception):
    """Preparation stopped because the worker is shutting down or lost the
    run's lease; `GenerationService._interrupted` decides what that means."""


# A drain-loop iteration can fail on a transient DB error (a Postgres
# restart, a connection reset, ...) - retry a bounded number of times with a
# linear backoff before giving up and tearing down the still-running CLI
# subprocess (issue #48), rather than dying on the very first hiccup.
_DRAIN_MAX_CONSECUTIVE_FAILURES = 5
# `regen_history/<this>` names the run that took the regenerate backups next to it.
_REGEN_OWNER_FILENAME = "owner"


def _read_text_or_none(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return None


def rollback_regenerate_sync(out_dir: Path, cli_key: str, run_id: str) -> None:
    """Undo `GenerationService._backup_before_regenerate_sync`'s mutations: restore
    `structure_graph.json` and the target section's Markdown from their
    pre-attempt backups (or, if a section didn't exist before this
    attempt - no backup was ever taken for it - remove whatever a
    failed/cancelled CLI run may have partially written), then clear
    the backups so a *later* regenerate attempt on this node doesn't
    find and restore this one's stale snapshot instead of its own."""
    history_dir = out_dir / "regen_history"
    owner = history_dir / _REGEN_OWNER_FILENAME
    if _read_text_or_none(owner) != run_id:
        return  # this run never got to touch the work dir
    graph_backup = history_dir / "structure_graph.json.prev"
    section_backup = history_dir / f"{cli_key}.md.prev"
    graph_path = out_dir / "structure_graph.json"
    section_path = out_dir / "sections" / f"{cli_key}.md"

    if graph_backup.is_file():
        shutil.copyfile(graph_backup, graph_path)
        graph_backup.unlink()

    if section_backup.is_file():
        section_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(section_backup, section_path)
        section_backup.unlink()
    elif section_path.is_file():
        section_path.unlink()
    owner.unlink()


# `locked_by` of a run the API holds in its project's lane while it ends it (issue #324).
API_CANCEL_HOLDER = "api:cancel"


def regenerate_prepared(run: Run) -> bool:
    """Whether a claim of this regenerate run got through its preparation: the backups next to
    the work dir's sections are this run's (`regen_history/owner`)."""
    owner = Path(run.work_dir) / book_command.OUT_DIRNAME / "regen_history" / _REGEN_OWNER_FILENAME
    return _read_text_or_none(owner) == str(run.id)


async def roll_back_regenerate(run: Run, outline: OutlineRepository, cli_key: str | None = None) -> None:
    """`rollback_regenerate_sync` for a `regenerate_section` run that ends without succeeding, from
    whichever process ends it: the worker (`GenerationService`), or the API holding the run's
    lane when the run is cancelled while `queued` after a claim got through its preparation and
    handed it back (issue #324; the API mounts the runs volume). `cli_key`: the target's key when the caller knows it;
    else read from the outline. Best-effort: a failure is logged, never raised."""
    if run.kind != RunKind.regenerate_section:
        return
    try:
        if not cli_key:
            if run.target_node_id is None:
                return
            positioned = {n.id: n for n in assign_positions(await outline.list(run.project_id))}
            node = positioned.get(run.target_node_id)
            cli_key = node.cli_key if node is not None else None
        if not cli_key:
            return
        out_dir = Path(run.work_dir) / book_command.OUT_DIRNAME
        await run_in_threadpool(rollback_regenerate_sync, out_dir, cli_key, str(run.id))
    except Exception:  # noqa: BLE001 - rollback is best-effort
        logger.exception("run %s: failed to roll back regenerate changes", run.id)


# Matches an absolute filesystem path (`/app/runs/<uuid>/out/...`, a MinIO/S3
# endpoint URL's path component, ...) or an `http(s)://` URL - the shapes a
# raw boto3/OSError message tends to carry (issue #82). Two or more path
# segments after the leading `/`, so short, harmless things aren't flagged.
_SENSITIVE_MESSAGE_RE = re.compile(r"https?://|/(?:[\w.\-]+/)+[\w.\-]*")

# Per-user LLM key: shown verbatim to the user, both as the 409 on admission and (when the
# policy changed after queueing) as the failed run's `error`. Contains no path/URL, so
# `_sanitize_run_error` passes it through.
LLM_KEY_REQUIRED_MESSAGE = "This needs your own LLM API key. Add it in your account settings."
LLM_KEY_REQUIRED_CODE = "llm_key_required"
LLM_KEY_UNDECRYPTABLE_MESSAGE = (
    "Your stored LLM API key could not be decrypted (the server's encryption key was "
    "changed); set your key again in your account settings"
)

_GENERIC_RUN_FAILURE_MESSAGE = (
    "run failed due to an internal error; see the worker logs for details"
)


class _RunRefused(Exception):
    """The worker refuses a claimed run before it starts; `str(exc)` is already a
    user-facing message, safe to persist as `run.error`."""


class _LlmKeyUnavailable(_RunRefused):
    """`GenerationService._resolve_user_llm_key`'s refusal."""


# Issue #341: the run was queued by someone who has since lost the right to start runs in
# the project (removed, left, or now a reviewer/reader).
STARTER_LOST_ACCESS_MESSAGE = (
    "The person who started this run can no longer start runs in this project"
)


def _sanitize_run_error(message: str) -> str:
    """`GenerationService.execute`'s catch-all hands whatever exception it
    caught here to `_fail`, which persists it verbatim as `run.error` and
    the terminal `done` event's payload - both returned directly to API
    clients. A raw `str(exc)` can carry a boto3 S3 endpoint URL and
    bucket/key, or an absolute filesystem path under the run's work
    directory; neither belongs in a client-facing response (issue #82). The
    real exception, with its real message and traceback, is always still
    logged server-side by `execute`'s `logger.exception` right before this
    runs - only what's stored/returned to the API is generalized here, and
    only when it actually looks sensitive (an ordinary, already-safe message
    like `"CLI exited with code 1"` or a deliberately-raised, human-authored
    `RuntimeError` passes through unchanged)."""
    if _SENSITIVE_MESSAGE_RE.search(message):
        return _GENERIC_RUN_FAILURE_MESSAGE
    return message


class RunService:
    def __init__(
        self,
        run_repository: RunRepository,
        run_event_repository: RunEventRepository,
        project_repository: ProjectRepository,
        run_artifact_repository: RunArtifactRepository,
        file_repository: FileRepository,
        outline_repository: OutlineRepository,
        settings: Settings,
        user_repository: UserRepository | None = None,
        model_catalog: ModelCatalog | None = None,
        digest_repository: DigestRepository | None = None,
        figure_repository: SourceFigureRepository | None = None,
    ) -> None:
        # Issue #449: a `digest` run records each chapter's digest as it is when it is queued.
        self._digests = digest_repository
        # Issue #459: an `alt_text` run leaves out the figures whose text alternative is confirmed.
        self._figures = figure_repository
        self._runs = run_repository
        self._events = run_event_repository
        self._projects = project_repository
        self._artifacts = run_artifact_repository
        self._files = file_repository
        self._outline = outline_repository
        self._settings = settings
        # Only consulted under `LLM_KEY_POLICY=required` (per-user LLM key), to tell
        # whether the starting user has stored a key.
        self._users = user_repository
        # What the endpoint offers, for the model of a run built on an earlier one (issue #433).
        self._catalog = model_catalog

    async def _has_digests(self, project_id: uuid.UUID) -> bool:
        """Whether the project has a chapter digest (issue #484)."""
        return self._digests is not None and bool(await self._digests.list(project_id))

    async def _derived_model(
        self, base_run: Run, project: Project | None, *, required: bool
    ) -> ModelChoice:
        """The model of a run built on `base_run` (a regenerate, a citation check, an export, a
        retry; issue #433): `base_run`'s while the endpoint offers it, else the project's, else
        the deployment's (`api.application.model_choice`). `required`: refuse when the endpoint
        offers none of them (409 `llm_model_unavailable`); otherwise (an export, which calls a
        model only to write a section missing from the work directory) `base_run`'s is kept."""
        deployment = default_llm_model(self._settings)
        project_model = project.llm_model if project is not None else deployment
        choice = choose_model(
            [base_run.options.llm_model, project_model, deployment],
            offered=await offered_models(self._catalog),
            refused=refused_models(await self._runs.list_by_work_dir(base_run.work_dir)),
        )
        if choice.model is not None:
            return choice
        if required:
            raise Conflict(model_unavailable_message(project_model), code="llm_model_unavailable")
        return ModelChoice(model=base_run.options.llm_model or project_model)

    async def _add_derived(self, run: Run, choice: ModelChoice) -> Run:
        """Add `run`; a model switch is its first event, written with the run, so the run's
        record says which model ran instead of which one it was based on."""
        events: list[RunEvent] = []
        if choice.replaced is not None and choice.model is not None:
            message = switch_message(choice.replaced, choice.model)
            logger.info("run %s (%s): %s", run.id, run.kind.value, message)
            events.append(
                RunEvent(
                    seq=1,
                    ts=datetime.now(timezone.utc),
                    level="warning",
                    stage="setup",
                    message=message,
                    payload={"llmModel": choice.model, "replacedModel": choice.replaced},
                )
            )
        return await self._runs.add(run, events=events)

    async def _llm_key_missing(self, started_by: uuid.UUID | None) -> bool:
        """True when the policy is `required` and `started_by` has no stored key - the
        input `queue_admission_blocker` needs for its per-user-key rule."""
        if self._settings.llm_key_policy != "required":
            return False
        if started_by is None or self._users is None:
            return True
        user = await self._users.get_by_id(started_by)
        # A deactivated user counts as having no key (the worker applies the same rule).
        return user is None or not user.is_active or user.llm_api_key_encrypted is None

    async def _has_own_llm_key(self, started_by: uuid.UUID | None) -> bool:
        """Whether a run `started_by` starts uses their own LLM key (the worker's rule: a stored
        key of an active user, with per-user keys enabled), not the deployment's."""
        if started_by is None or self._users is None or LlmKeyCipher.from_settings(self._settings) is None:
            return False
        user = await self._users.get_by_id(started_by)
        return user is not None and user.is_active and user.llm_api_key_encrypted is not None

    async def _get(self, run_id: uuid.UUID) -> Run:
        run = await self._runs.get(run_id)
        if run is None:
            raise NotFound(f"run {run_id} does not exist")
        return await self._fill_llm_model(run)

    async def _fill_llm_model(self, run: Run) -> Run:
        """Backfills `run.options.llm_model` for a row persisted before that field existed
        (issue #128) - `_run_options_from_json`'s dataclass-default tolerance leaves it `None`
        on those, but `RunOptionsOut.llmModel` is a required string on the wire. Falls back to
        the run's own project's current `llm_model`, or the deployment default if the project is
        gone too - never mutates the stored row, just what a read of it reports."""
        if run.options.llm_model:
            return run
        project = await self._projects.get(run.project_id)
        fallback = project.llm_model if project is not None else default_llm_model(self._settings)
        return dataclass_replace(run, options=dataclass_replace(run.options, llm_model=fallback))

    async def create(
        self,
        project_id: uuid.UUID,
        *,
        outline: Literal["project", "generate"] = "project",
        output_format: Literal["markdown", "latex", "pdf", "docx"] | None = None,
        allow_subdivision: bool = True,
        enable_web_rag: bool = False,
        audit_book: bool = False,
        audit_book_mode: Literal["off", "warn", "strict"] = "warn",
        legacy_tex: bool = False,
        fail_fast_schema: bool = False,
        llm_model: str | None = None,
        started_by: uuid.UUID | None = None,
        unlock_all: bool = False,
    ) -> Run:
        """`unlock_all` (issue #113) clears every content lock of the project
        as part of queueing this run - only once every validation and
        admission check has passed, so a rejected request (409 lane full,
        422 options) never leaves the project unlocked with no run started,
        which a client-side "unlock, then create" sequence could."""
        project = await self._projects.get(project_id)
        if project is None:
            raise NotFound(f"project {project_id} does not exist")
        await self._runs.lock_project_for_admission(project_id)
        lane = await self._runs.list_active_for_project(project_id)
        blocker = queue_admission_blocker(
            blocked_by_full_run=False,
            lane_runs=lane,
            cap=self._settings.max_queued_runs_per_project,
            llm_key_missing=await self._llm_key_missing(started_by),
        )
        if blocker is not None:
            raise _admission_conflict(blocker)
        if unlock_all and any(run.kind == RunKind.full for run in lane):
            # The active full run's import reads each lock when it finishes: lifting them now would
            # let it replace what was edited under them (issue #364, `OutlineService.unlock_all`).
            raise Conflict(
                "a full run is active; a content lock cannot be lifted until it finishes or is "
                "cancelled",
                code="run_active",
            )

        resolved_output_format = output_format or project.output_format.value
        # Both combinations "succeed" with no useful output instead of
        # erroring (issue #79): `legacyTex` makes `book_command.build_command`
        # emit `--legacy-tex --export-tex --no-pdf`
        # (`content_format="latex"`, so `md_first=False` in
        # `book_pipeline.py`), but Markdown assembly requires `md_first` and
        # TeX assembly's own `content_format == "markdown"` branch never
        # runs - nothing gets assembled. `auditBook`'s audit
        # (`book_pipeline.py`'s `audit_latex`) needs a `tex_path`, which a
        # markdown-only run never produces, so the option is silently a
        # no-op there too.
        if legacy_tex and resolved_output_format == "markdown":
            raise ValidationFailed(
                "legacyTex is only valid with outputFormat 'latex' or 'pdf', not 'markdown'"
            )
        if audit_book and resolved_output_format == "markdown":
            raise ValidationFailed(
                "auditBook has no effect with outputFormat 'markdown' (the audit runs "
                "against the LaTeX build, which a markdown-only run never produces)"
            )
        if legacy_tex and outline == "project" and not unlock_all:
            # Issue #113: the legacy path generates LaTeX, and a locked
            # section's text is Markdown - the CLI would copy it verbatim
            # into a `.tex` file.
            flat = await self._outline.list(project_id)
            if any(node.content_locked for node in flat):
                raise ValidationFailed(
                    "legacyTex cannot be combined with content-locked sections (their "
                    "text is Markdown); unlock them first or run without legacyTex"
                )

        # Resolution order (issue #128): the request's own `llmModel`, else the project's -
        # `project.llm_model` is never `None` (see `Project.llm_model`'s docstring), so this is
        # always a concrete model id, persisted on the run's own `options` from here on.
        resolved_llm_model = (llm_model or "").strip() or project.llm_model
        options = RunOptions(
            outline=outline,
            output_format=resolved_output_format,
            allow_subdivision=allow_subdivision,
            enable_web_rag=enable_web_rag,
            audit_book=audit_book,
            audit_book_mode=audit_book_mode,
            legacy_tex=legacy_tex,
            fail_fast_schema=fail_fast_schema,
            llm_model=resolved_llm_model,
            citation_style=project.citation_style,
            extended_reviews=project.extended_reviews,
            ai_statement=project.ai_statement,
            digests=project.chapter_digests,
            draft_digests=False,
            digest_keys=[],
        )

        run_id = uuid.uuid4()
        now = datetime.now(timezone.utc)
        run = Run(
            id=run_id,
            project_id=project_id,
            kind=RunKind.full,
            status=RunStatus.queued,
            options=options,
            base_run_id=None,
            target_node_id=None,
            target_node_previous_status=None,
            work_dir=str(Path(self._settings.runs_dir) / str(run_id)),
            exit_code=None,
            error=None,
            cancel_requested=False,
            locked_by=None,
            heartbeat_at=None,
            queued_at=now,
            started_at=None,
            finished_at=None,
            total_tokens=None,
            total_cost_usd=None,
            started_by=started_by,
        )
        if unlock_all:
            # Last thing before the insert: everything that can reject this
            # request has already run. The worker reads the outline fresh
            # when the run *starts*, so the cleared locks are what it sees.
            await self._outline.clear_content_locked(project_id)
        created = await self._runs.add(run)

        # `last_run_id` is deliberately *not* set to this just-queued run
        # here (issue #66): `_resolvable_base_run` (regenerate/export) treats
        # it as "the base to resume from", so eagerly pointing it at a run
        # that hasn't succeeded yet meant one failed/cancelled/still-queued
        # full run permanently blocked regenerate/export until another full
        # run succeeded - even though the *previous* succeeded run's work
        # dir was still on disk and perfectly resumable. Only
        # `GenerationService._import_graph`/`_import_target_node` (worker
        # side, on an actually succeeded run) advance it now. The
        # `updated_at` bump is left as-is - queueing a run is still activity
        # worth reordering the project hub list by.
        project.updated_at = now
        # Only these two columns - a concurrent `PATCH /projects/{id}`
        # reading `project` in between must not have its own change
        # reverted by this write's stale copy of everything else (issue
        # #56).
        await self._projects.update(project, fields=("last_run_id",))
        return created

    async def get(self, run_id: uuid.UUID) -> Run:
        return await self._get(run_id)

    async def list(
        self,
        project_id: uuid.UUID,
        *,
        limit: int,
        offset: int,
        statuses: list[RunStatus] | None = None,
        kinds: list[RunKind] | None = None,
    ) -> tuple[list[Run], int]:
        if await self._projects.get(project_id) is None:
            raise NotFound(f"project {project_id} does not exist")
        runs, total = await self._runs.list(project_id, limit, offset, statuses=statuses, kinds=kinds)
        return [await self._fill_llm_model(run) for run in runs], total

    async def queue_position(self, run: Run) -> int | None:
        """1-based position of `run` among its project's other `queued`
        runs, or `None` once it's running/terminal (issue #134). Thin
        pass-through kept on the service (rather than read straight off the
        repository by routers) so it goes through the same layer every
        other run read does."""
        return await self._runs.queue_position(run)

    async def propose(
        self,
        project_id: uuid.UUID,
        *,
        node_id: uuid.UUID | None = None,
        hint: str | None = None,
        instruction: str | None = None,
        started_by: uuid.UUID | None = None,
    ) -> Run:
        """Queue an outline proposal (issue #185): a `plan` run of the engine's
        `--plan-only` - the whole outline, or with `node_id` that node's
        sections. It writes nothing back; the client reads the proposal as a
        draft (`OutlineImportService.proposal`) and applies it like an
        import. A new proposal replaces the project's unfinished one; while
        another kind of run is queued or running there is none (409)."""
        project = await self._projects.get(project_id)
        if project is None:
            raise NotFound(f"project {project_id} does not exist")
        node_key: str | None = None
        if node_id is not None:
            flat = assign_positions(await self._outline.list(project_id))
            node = next((n for n in flat if n.id == node_id), None)
            if node is None:
                raise NotFound(f"outline node {node_id} does not exist")
            locked = [n for n in flat if n.content_locked and node_id in _ancestor_ids(n, flat)]
            if node.content_locked or locked:
                raise Conflict(
                    f"outline node {node_id} holds content-locked sections; unlock them first"
                )
            node_key = node.cli_key
        # Refused before anything changes (issue #481): a person without the key the policy asks
        # for must not cancel the proposal someone else is waiting for.
        key_missing = await self._llm_key_missing(started_by)
        if key_missing:
            raise _admission_conflict(LLM_KEY_REQUIRED_MESSAGE)
        # Cancelling commits (and so releases the admission lock): take it again
        # and look again until no other proposal is left, so two requests at
        # once still leave exactly one proposal running.
        for _attempt in range(3):
            await self._runs.lock_project_for_admission(project_id)
            lane = await self._runs.list_active_for_project(project_id)
            if any(run.kind != RunKind.plan for run in lane):
                raise Conflict(
                    f"project {project_id} has an active run; propose an outline once it finishes"
                )
            earlier = [run for run in lane if not run.cancel_requested]
            if not earlier:
                break
            for run in earlier:
                await self._runs.request_cancel(run.id)
        else:
            raise Conflict(f"another outline proposal for project {project_id} is starting")
        blocker = queue_admission_blocker(
            blocked_by_full_run=False,
            lane_runs=[],
            cap=self._settings.max_queued_runs_per_project,
            llm_key_missing=key_missing,
        )
        if blocker is not None:
            raise _admission_conflict(blocker)
        run_id = uuid.uuid4()
        now = datetime.now(timezone.utc)
        run = Run(
            id=run_id,
            project_id=project_id,
            kind=RunKind.plan,
            status=RunStatus.queued,
            options=RunOptions(
                outline="project" if node_key else "generate",
                output_format="markdown",
                llm_model=project.llm_model,
                plan_only=True,
                plan_node_key=node_key,
                plan_hint=(hint or "").strip() or None,
                plan_instruction=(instruction or "").strip() or None,
            ),
            base_run_id=None,
            target_node_id=node_id,
            target_node_previous_status=None,
            work_dir=str(Path(self._settings.runs_dir) / str(run_id)),
            exit_code=None,
            error=None,
            cancel_requested=False,
            locked_by=None,
            heartbeat_at=None,
            queued_at=now,
            started_at=None,
            finished_at=None,
            total_tokens=None,
            total_cost_usd=None,
            started_by=started_by,
        )
        return await self._runs.add(run)

    async def cancel_queued_of(self, project_id: uuid.UUID, user_id: uuid.UUID) -> int:
        """Cancel the runs `user_id` queued in the project and that have not
        started (a member who lost the right to start them, issue #341); a
        running one finishes. How many were cancelled."""
        queued, _total = await self._runs.list(
            project_id, self._settings.max_queued_runs_per_project + 50, 0, statuses=[RunStatus.queued]
        )
        cancelled = 0
        for run in queued:
            if run.started_by != user_id:
                continue
            try:
                if (await self.cancel(run.id)).status == RunStatus.cancelled:
                    cancelled += 1
            except (Conflict, NotFound):
                continue  # claimed or finished meanwhile
        return cancelled

    async def cancel(self, run_id: uuid.UUID) -> Run:
        run = await self._get(run_id)
        if run.status not in (RunStatus.queued, RunStatus.running):
            raise Conflict(f"run {run_id} is already {run.status.value}")

        if (
            run.status == RunStatus.queued
            and run.kind == RunKind.regenerate_section
            and await run_in_threadpool(regenerate_prepared, run)
        ):
            # A claim got through the run's preparation and handed it back (a worker shutting
            # down, #322; a stale requeue): the shared work dir holds its backups (#324).
            return await self._fill_llm_model(await self._cancel_prepared_regenerate(run))

        # `request_cancel` only ever touches the specific column(s) each
        # transition needs, guarded by the row's *current* status, instead
        # of overwriting the whole row from this (potentially already
        # stale) `run` snapshot - see its docstring for the lost-update race
        # this closes (issue #56): a queued run claimed by a worker, or a
        # running run that the worker's own `_finalize`/`_fail` finished,
        # in the narrow window between the read above and this write.
        saved, ended = await self._runs.request_cancel(run_id)
        if saved is None:
            raise NotFound(f"run {run_id} does not exist")

        if ended:
            # We won the "queued -> cancelled" transition (a worker never
            # got to claim it first) - the worker's own `_finalize`/`_fail`
            # never run for this run, so do here what they would have done:
            # without a "done" event, `GET /runs/{id}/events/stream` polled
            # forever (issue #63), and a `regenerate_section` target node
            # stayed at `drafting` forever.
            await self._revert_target_status(saved)
            next_seq = await self._events.max_seq(run_id) + 1
            await self._events.append_batch(run_id, [build_done_event(saved, next_seq)])
        # Else: still `running` (a worker holds it) - `cancel_requested` is
        # now set, and the worker's own drain loop/`_finalize` will notice
        # and wind it down; there's nothing more for the API to do here.
        # `request_cancel` reads straight from the repository, bypassing `_get`'s backfill
        # above - fill it here too so a legacy run's `llmModel` is never `null` on this
        # response either.
        return await self._fill_llm_model(saved)

    async def _cancel_prepared_regenerate(self, run: Run) -> Run:
        """End a queued regenerate run whose released claim left its backups in the base work
        dir, which the project's other runs share: only while holding the project's lane
        (`hold_for_cancel`), so no export or other regenerate starts there while the work dir is
        rolled back. When the lane is taken (another run of the project is running) or the run
        moved on meanwhile, only the cancel is recorded: the claim that next takes the lane ends
        the run and rolls it back (`GenerationService._execute`)."""
        if not await self._runs.hold_for_cancel(run.id, API_CANCEL_HOLDER):
            saved = await self._runs.flag_cancel(run.id)
            if saved is None:
                raise NotFound(f"run {run.id} does not exist")
            return saved
        held = await self._runs.get(run.id)
        assert held is not None  # held under our lock a moment ago; runs are never deleted
        await roll_back_regenerate(held, self._outline)
        await self._revert_target_status(held)
        ended = await self._runs.finalize(
            dataclass_replace(
                held, status=RunStatus.cancelled, error="run was cancelled",
                cancel_requested=True, finished_at=datetime.now(timezone.utc),
            ),
            expected_locked_by=API_CANCEL_HOLDER,
        )
        if ended is None:  # the stale sweep took it back meanwhile: its next claim ends it
            current = await self._runs.get(run.id)
            return current if current is not None else held
        next_seq = await self._events.max_seq(run.id) + 1
        await self._events.append_batch(run.id, [build_done_event(ended, next_seq)])
        return ended

    async def _revert_target_status(self, run: Run) -> None:
        """A regenerate run's target back to the status it had before the run was queued."""
        if run.target_node_id is None or run.target_node_previous_status is None:
            return
        node = await self._outline.get(run.target_node_id)
        if node is not None:
            await self._outline.update(
                dataclass_replace(
                    node, status=run.target_node_previous_status, updated_at=datetime.now(timezone.utc)
                ),
                fields=("status",),
            )

    async def events(
        self, run_id: uuid.UUID, *, after_seq: int, limit: int
    ) -> tuple[list[RunEvent], int]:
        await self._get(run_id)
        return await self._events.list(run_id, after_seq, limit)

    async def artifacts(
        self, run_id: uuid.UUID, *, limit: int, offset: int, kind: ArtifactKind | None = None
    ) -> tuple[list[tuple[RunArtifact, File]], int]:
        await self._get(run_id)
        artifacts_, total = await self._artifacts.list(run_id, limit, offset, kind)
        # One batched lookup instead of one `SELECT` per artifact (issue
        # #51) - a run produces one artifact per section plus reviews, so
        # 50-200 rows here is normal.
        files_by_id = await self._files.get_many([artifact.file_id for artifact in artifacts_])
        pairs = [
            (artifact, files_by_id[artifact.file_id])
            for artifact in artifacts_
            if artifact.file_id in files_by_id
        ]
        return pairs, total

    async def artifact_counts_by_kind(self, run_id: uuid.UUID) -> dict[ArtifactKind, int]:
        """Backs `GET /runs/{id}/artifacts/summary` (issue #129 review, fix
        6) - lets the frontend's "N of M sections generated" counter and
        per-kind `ArtifactsList` paging know each kind's total without
        fetching (and counting) every artifact page by page."""
        await self._get(run_id)
        return await self._artifacts.count_by_kind(run_id)

    async def _resolvable_base_run(self, project_id: uuid.UUID, base_run_id: uuid.UUID | None) -> Run:
        """The most recent `full`/`regenerate_section` run whose work
        directory a `regenerate_section` run can resume from - `409` with
        guidance to start a full run for every way that isn't possible."""
        if base_run_id is None:
            raise Conflict(
                f"project {project_id} has no previous run; start a full run first"
            )
        base_run = await self._runs.get(base_run_id)
        if (
            base_run is None
            or base_run.kind not in (RunKind.full, RunKind.regenerate_section)
            or base_run.status != RunStatus.succeeded
        ):
            raise Conflict(
                f"project {project_id}'s last run is not a succeeded full/regenerate_section "
                "run; start a full run first"
            )
        if not Path(base_run.work_dir).is_dir():
            raise Conflict(
                f"run {base_run.id}'s work directory no longer exists; start a full run first"
            )
        return base_run

    async def regenerate_node(
        self,
        project_id: uuid.UUID,
        node_id: uuid.UUID,
        *,
        prompt_modifier: str | None = None,
        started_by: uuid.UUID | None = None,
    ) -> Run:
        project = await self._projects.get(project_id)
        if project is None:
            raise NotFound(f"project {project_id} does not exist")
        # Acquired up front, before the outline read below, not just before
        # `list_active_for_project` - the node's `status == DRAFTING` check
        # right below reads state this same call later writes
        # (`self._outline.update(..., status=DRAFTING, ...)` near the end
        # of this method), so two concurrent `regenerate` requests for the
        # *same* node need the whole read-check-write serialized per
        # project, not just the admission lane check (issue #134 review).
        await self._runs.lock_project_for_admission(project_id)

        flat = await self._outline.list(project_id)
        flat_by_id = {n.id: n for n in flat}
        positioned = {node.id: node for node in assign_positions(flat)}
        node = positioned.get(node_id)
        if node is None:
            raise NotFound(f"outline node {node_id} does not exist")
        if not node.cli_key:
            raise Conflict(f"outline node {node_id} has no cli_key; start a full run first")
        if any(n.parent_id == node_id for n in flat):
            # The CLI only ever writes `sections/<key>.md` for leaves
            # (`book_builder.py:generate_contents`) - a parent node has no
            # section file to delete, so `--resume` regenerates nothing,
            # the run still reports `succeeded`, and the node was left
            # stuck at `drafting` forever (issue #77).
            raise Conflict(
                f"outline node {node_id} has child sections; regenerate only "
                "applies to leaf nodes"
            )
        if node.content_locked:
            # Issue #113: `_prepare_regenerate` deletes the target's
            # `sections/<cli_key>.md` - precisely what the lock exists to
            # prevent - and regenerating a section the user asked to keep is
            # self-contradictory.
            raise Conflict(
                f"outline node {node_id} is content-locked; unlock it first to regenerate it"
            )
        if node.status == NodeStatus.DRAFTING:
            # Issue #134: with a project no longer limited to one
            # queued-or-running run at a time, two `regenerate` requests for
            # the *same* node can both pass every other guard here and both
            # queue - the second's `target_node_previous_status` would then
            # capture `drafting` (the first request's own in-flight status,
            # not the node's real prior status), and whichever of the two
            # runs finishes last wins the outline update while the other's
            # cancel/finalize path can restore `drafting` right back onto a
            # node with nothing left running for it, stuck there forever
            # (the same class of bug as issues #63/#77). Reject the second
            # request outright instead of racing it.
            raise Conflict(
                f"outline node {node_id} already has a regenerate queued or "
                "running; wait for it to finish or cancel it"
            )

        lane = await self._runs.list_active_for_project(project_id)
        blocker = queue_admission_blocker(
            blocked_by_full_run=True,
            lane_runs=lane,
            cap=self._settings.max_queued_runs_per_project,
            llm_key_missing=await self._llm_key_missing(started_by),
        )
        if blocker is not None:
            raise _admission_conflict(blocker)

        base_run = await self._resolvable_base_run(project_id, project.last_run_id)

        # A structural edit (new/removed/moved node, retitled project, ...)
        # since `base_run` would make its frozen `structure_graph.json`
        # inconsistent with the current outline - `--resume` never re-runs
        # `subdivide_graph`, so the only safe path forward there is a new
        # `full` run.
        if base_run.options.outline == "generate":
            # A `generate`-mode base run never sent the outline to the CLI
            # at all (`_prepare_work_dir`'s `include_outline=False`), so the
            # rendered spec TXT below is just the project header regardless
            # of outline edits - hashing it can never detect drift here.
            # Instead, compare this node's `cli_key` *as recorded at import
            # time* (`graph_import._new_node`, issue #58/#62) against what
            # the outline's *current* shape recomputes for it
            # (`node.cli_key`, from `positioned` above) - a structural edit
            # anywhere that shifts this node's position changes the
            # recomputed key, which is exactly the drift that would
            # otherwise make `_prepare_regenerate` delete/regenerate the
            # wrong CLI section and `import_single_node` write its content
            # back onto the wrong outline row. A node imported before this
            # persistence existed has no stored `cli_key` to compare
            # against - nothing to detect drift with, so (as before) it's
            # let through.
            stored_cli_key = flat_by_id[node_id].cli_key
            if stored_cli_key and stored_cli_key != node.cli_key:
                raise Conflict(
                    "the outline has changed since the base run; start a full run"
                )
        else:
            # Re-rendering the current project/outline into the same TXT
            # `_prepare_work_dir` would have produced and comparing its
            # hash to what the base run actually saw catches structural
            # drift here, synchronously, instead of only failing once the
            # worker gets to it.
            # The outline the base run's import left (issue #237: with the sub-sections the
            # engine created) - or, for a work dir from before that was recorded, the spec
            # the engine was given.
            current_sha256 = _spec_sha256(project, build_tree(flat))
            stored_sha256 = await run_in_threadpool(
                _read_imported_spec_sha256, base_run.work_dir
            ) or await run_in_threadpool(_read_graph_input_sha256, base_run.work_dir)
            if stored_sha256 and stored_sha256 != current_sha256:
                raise Conflict(
                    "the outline has changed since the base run; start a full run"
                )

        choice = await self._derived_model(base_run, project, required=True)
        chapter = node
        while chapter.parent_id is not None and chapter.parent_id in positioned:
            chapter = positioned[chapter.parent_id]
        digests = project.chapter_digests and await self._has_digests(project_id)
        now = datetime.now(timezone.utc)
        options = dataclass_replace(
            base_run.options,
            resume=True,
            outline=base_run.options.outline,
            prompt_modifier=prompt_modifier,
            check_citations=False,
            check_keys=[],
            llm_model=choice.model,
            citation_style=project.citation_style,
            extended_reviews=project.extended_reviews,
            ai_statement=project.ai_statement,
            # Issue #484: digests come with a full run (or Draft). A regenerated section redrafts
            # its own chapter's digest only (not every chapter still without one), and only once
            # the book has digests; before that a regeneration drafts none.
            digests=digests,
            draft_digests=False,
            digest_keys=[chapter.cli_key] if digests and chapter.cli_key else [],
        )
        run = Run(
            id=uuid.uuid4(),
            project_id=project_id,
            kind=RunKind.regenerate_section,
            status=RunStatus.queued,
            options=options,
            base_run_id=base_run.id,
            target_node_id=node_id,
            target_node_previous_status=node.status,
            work_dir=base_run.work_dir,
            exit_code=None,
            error=None,
            cancel_requested=False,
            locked_by=None,
            heartbeat_at=None,
            queued_at=now,
            started_at=None,
            finished_at=None,
            total_tokens=None,
            total_cost_usd=None,
            started_by=started_by,
        )
        created = await self._add_derived(run, choice)
        await self._outline.update(
            dataclass_replace(node, status=NodeStatus.DRAFTING, updated_at=now),
            fields=("status",),
        )
        return created

    async def export(
        self,
        run_id: uuid.UUID,
        *,
        output_format: Literal["latex", "pdf", "docx"],
        started_by: uuid.UUID | None = None,
    ) -> Run:
        base_run = await self._get(run_id)
        if base_run.kind in LIGHT_RUN_KINDS and base_run.base_run_id is not None:
            # A citation check (issue #386) produced no book of its own: export from the run whose
            # work directory it checked in.
            base_run = await self._get(base_run.base_run_id)
        if base_run.status != RunStatus.succeeded:
            raise Conflict(f"run {run_id} did not succeed; cannot export from it")
        if not Path(base_run.work_dir).is_dir():
            raise Conflict(
                f"run {run_id}'s work directory no longer exists; start a full run first"
            )

        await self._runs.lock_project_for_admission(base_run.project_id)
        lane = await self._runs.list_active_for_project(base_run.project_id)
        blocker = queue_admission_blocker(
            blocked_by_full_run=True,
            lane_runs=lane,
            cap=self._settings.max_queued_runs_per_project,
            llm_key_missing=await self._llm_key_missing(started_by),
        )
        if blocker is not None:
            raise _admission_conflict(blocker)

        project = await self._projects.get(base_run.project_id)
        choice = await self._derived_model(base_run, project, required=False)
        now = datetime.now(timezone.utc)
        options = dataclass_replace(
            base_run.options,
            resume=True,
            export_tex_only=True,
            output_format=output_format,
            prompt_modifier=None,
            check_citations=False,
            check_keys=[],
            llm_model=choice.model,
            citation_style=project.citation_style if project is not None else base_run.options.citation_style,
            extended_reviews=project.extended_reviews if project is not None else base_run.options.extended_reviews,
            ai_statement=project.ai_statement if project is not None else base_run.options.ai_statement,
            digests=project.chapter_digests if project is not None else base_run.options.digests,
            draft_digests=False,
            digest_keys=[],
        )
        run = Run(
            id=uuid.uuid4(),
            project_id=base_run.project_id,
            kind=RunKind.export,
            status=RunStatus.queued,
            options=options,
            base_run_id=base_run.id,
            target_node_id=None,
            target_node_previous_status=None,
            work_dir=base_run.work_dir,
            exit_code=None,
            error=None,
            cancel_requested=False,
            locked_by=None,
            heartbeat_at=None,
            queued_at=now,
            started_at=None,
            finished_at=None,
            total_tokens=None,
            total_cost_usd=None,
            started_by=started_by,
        )
        return await self._add_derived(run, choice)

    async def _admit_light_run(
        self, project_id: uuid.UUID, started_by: uuid.UUID | None
    ) -> tuple[Project, Run]:
        """Admission of a run that reads the text as it stands in the last run's work directory
        and takes one request beside the key's budget (`LIGHT_RUN_KINDS`: a citation check, a
        digest): queue rules as for any run, one such run at a time per project, per person and
        on the shared key, and an outline unchanged since the last run. Returns the project and
        the run whose work directory it uses."""
        project = await self._projects.get(project_id)
        if project is None:
            raise NotFound(f"project {project_id} does not exist")
        await self._runs.lock_project_for_admission(project_id)
        lane = await self._runs.list_active_for_project(project_id)
        blocker = queue_admission_blocker(
            blocked_by_full_run=True,
            lane_runs=lane,
            cap=self._settings.max_queued_runs_per_project,
            llm_key_missing=await self._llm_key_missing(started_by),
        )
        if blocker is not None:
            raise _admission_conflict(blocker)
        if (
            any(run.kind in LIGHT_RUN_KINDS for run in lane)
            or (started_by is not None and await self._runs.has_active_check_for_user(started_by))
            or (
                not await self._has_own_llm_key(started_by)
                and await self._runs.has_active_shared_key_check(
                    user_keys=LlmKeyCipher.from_settings(self._settings) is not None
                )
            )
        ):
            # One at a time per project, per person and on the shared key: such a run takes one
            # request beside the key's budget (the gateway's fourth), so two at once on one key
            # would take a run's.
            raise Conflict(
                "a citation check, a summary of chapters or a drafting of text alternatives is "
                "already queued or running; wait for it to finish or cancel it",
                code="check_active",
            )
        base_run = await self._resolvable_base_run(project_id, project.last_run_id)
        recorded = await run_in_threadpool(_read_imported_outline_version, Path(base_run.work_dir))
        if recorded is None or recorded != project.outline_version:
            raise Conflict(
                "the outline has changed since the last run; start a full run first",
                code="outline_changed",
            )
        return project, base_run

    async def draft_digests(
        self,
        project_id: uuid.UUID,
        node_id: uuid.UUID | None = None,
        *,
        started_by: uuid.UUID | None = None,
    ) -> Run:
        """Queue the drafting (issue #449) of one chapter's summary and key terms, or (`node_id`
        None) of every chapter's: from the chapters' text as it is when the run starts, in the
        last run's work directory, on the starter's key, one request at a time, admitted like a
        citation check. The draft replaces the chapter's digest - the author asked for it; the
        one it replaces stays in its history - unless someone changed that digest while the run
        ran (`_import_digests`). Needs the project's chapter digests on."""
        project = await self._projects.get(project_id)
        if project is None:
            raise NotFound(f"project {project_id} does not exist")
        if not project.chapter_digests:
            raise Conflict("chapter summaries are switched off for this project", code="digests_off")
        if Path(str(self._settings.cli_entrypoint)).name == book_command.LEGACY_ENTRYPOINT:
            raise Conflict("this deployment's CLI does not write chapter summaries", code="digests_unsupported")
        project, base_run = await self._admit_light_run(project_id, started_by)
        flat = assign_positions(await self._outline.list(project_id))
        chapters = [n for n in flat if n.parent_id is None]
        if node_id is not None:
            node = next((n for n in flat if n.id == node_id), None)
            if node is None:
                raise NotFound(f"outline node {node_id} does not exist")
            if node.parent_id is not None:
                raise Conflict("only a chapter has a summary", code="not_a_chapter")
            chapters = [node]
        current = {d.node_id: d for d in await self._digests.list(project_id)} if self._digests else {}
        if node_id is None:
            # The whole book never replaces a digest a person wrote or touched: only asking for that
            # one chapter does.
            chapters = [c for c in chapters if not (c.id in current and digest_protected(current[c.id]))]
        keys = [c.cli_key for c in chapters if c.cli_key and chapter_sections(c, flat)]
        if not keys:
            raise Conflict("no chapter with text to summarise", code="nothing_to_summarise")
        # Each chapter's digest as the author asked for the redraft: one changed after that (in the
        # queue or while the run ran) keeps its text (`GenerationService._import_digests`).
        by_key = {c.cli_key: c.id for c in chapters}
        bases = {
            key: digest_hash(current[by_key[key]].summary, current[by_key[key]].terms) if by_key[key] in current else ""
            for key in keys
        }
        choice = await self._derived_model(base_run, project, required=True)
        now = datetime.now(timezone.utc)
        options = dataclass_replace(
            base_run.options,
            resume=True,
            export_tex_only=False,
            output_format="markdown",
            prompt_modifier=None,
            plan_only=False,
            plan_node_key=None,
            plan_hint=None,
            plan_instruction=None,
            llm_model=choice.model,
            citation_style=project.citation_style,
            extended_reviews=project.extended_reviews,
            check_citations=False,
            check_keys=[],
            digests=True,
            draft_digests=True,
            digest_keys=keys,
            digest_bases=bases,
        )
        run = Run(
            id=uuid.uuid4(),
            project_id=project_id,
            kind=RunKind.digest,
            status=RunStatus.queued,
            options=options,
            base_run_id=base_run.id,
            target_node_id=node_id,
            target_node_previous_status=None,
            work_dir=base_run.work_dir,
            exit_code=None,
            error=None,
            cancel_requested=False,
            locked_by=None,
            heartbeat_at=None,
            queued_at=now,
            started_at=None,
            finished_at=None,
            total_tokens=None,
            total_cost_usd=None,
            started_by=started_by,
        )
        return await self._add_derived(run, choice)

    async def draft_alt_texts(
        self,
        project_id: uuid.UUID,
        figure_keys: list[str] | None = None,
        *,
        started_by: uuid.UUID | None = None,
    ) -> Run:
        """Queue the drafting (issue #459) of the text alternatives of figures the book places: the
        ones asked for (a confirmed one is redrafted too), or every placed picture without a
        confirmed one. A vision model call per figure, on the starter's key, one at a time, in the
        last run's work directory with the sections' current text; admitted like a citation check."""
        project = await self._projects.get(project_id)
        if project is None:
            raise NotFound(f"project {project_id} does not exist")
        if Path(str(self._settings.cli_entrypoint)).name == book_command.LEGACY_ENTRYPOINT:
            raise Conflict("this deployment's CLI does not draft text alternatives", code="alt_texts_unsupported")
        vision_off = _vision_unavailable()
        if vision_off:
            raise Conflict(f"text alternatives cannot be drafted: {vision_off}", code="vision_unavailable")
        project, base_run = await self._admit_light_run(project_id, started_by)
        placed = placed_in(await self._outline.list(project_id))
        keys = [key for key, *_rest in placed]
        if figure_keys:
            unknown = sorted(set(figure_keys) - set(keys))
            if unknown:
                raise NotFound(f"figure {unknown[0]} is not placed in the book")
            keys = [k for k in keys if k in set(figure_keys)]
        figures = {}
        if self._figures is not None:
            for key in keys:
                figures[key] = await self._figures.get_by_key(project_id, key)
            # Only pictures an export prints; for the whole book, not the confirmed ones.
            keys = [
                k for k in keys
                if printable(figures[k]) and (figure_keys or figures[k].alt_state != "confirmed")  # type: ignore[union-attr]
            ]
        if not keys:
            raise Conflict("no figure to describe", code="nothing_to_describe")
        choice = await self._derived_model(base_run, project, required=True)
        now = datetime.now(timezone.utc)
        options = dataclass_replace(
            base_run.options,
            resume=True,
            export_tex_only=False,
            output_format="markdown",
            prompt_modifier=None,
            plan_only=False,
            plan_node_key=None,
            plan_hint=None,
            plan_instruction=None,
            llm_model=choice.model,
            citation_style=project.citation_style,
            extended_reviews=project.extended_reviews,
            check_citations=False,
            check_keys=[],
            digests=False,
            draft_digests=False,
            digest_keys=[],
            digest_bases={},
            draft_alt_texts=True,
            figure_keys=keys,
            alt_texts_asked=bool(figure_keys),
            alt_bases={k: alt_basis(figures.get(k)) for k in keys} if figures else {},
        )
        run = Run(
            id=uuid.uuid4(),
            project_id=project_id,
            kind=RunKind.alt_text,
            status=RunStatus.queued,
            options=options,
            base_run_id=base_run.id,
            target_node_id=None,
            target_node_previous_status=None,
            work_dir=base_run.work_dir,
            exit_code=None,
            error=None,
            cancel_requested=False,
            locked_by=None,
            heartbeat_at=None,
            queued_at=now,
            started_at=None,
            finished_at=None,
            total_tokens=None,
            total_cost_usd=None,
            started_by=started_by,
        )
        return await self._add_derived(run, choice)

    async def check_citations(
        self,
        project_id: uuid.UUID,
        node_id: uuid.UUID | None = None,
        *,
        started_by: uuid.UUID | None = None,
    ) -> Run:
        """Queue the citation check (issue #386, A4) of one section, of every
        section under a chapter, or (`node_id` None) of the whole book: the
        check a run ends with, on the sections' text as it is when the run
        starts, in the last run's work directory, on the starter's key, one
        request at a time. Only sections with text are checked; nothing is
        generated and no text is written back (`_import_citation_check`)."""
        project, base_run = await self._admit_light_run(project_id, started_by)
        flat = assign_positions(await self._outline.list(project_id))
        if node_id is not None and all(node.id != node_id for node in flat):
            raise NotFound(f"outline node {node_id} does not exist")
        keys = _check_targets(flat, node_id)
        if not keys:
            raise Conflict("no section with text to check", code="nothing_to_check")
        choice = await self._derived_model(base_run, project, required=True)
        now = datetime.now(timezone.utc)
        options = dataclass_replace(
            base_run.options,
            resume=True,
            export_tex_only=False,
            output_format="markdown",
            prompt_modifier=None,
            plan_only=False,
            plan_node_key=None,
            plan_hint=None,
            plan_instruction=None,
            llm_model=choice.model,
            citation_style=project.citation_style,
            extended_reviews=project.extended_reviews,
            check_citations=True,
            # The sections with text now, for the whole book too: a leaf cleared since keeps its
            # cards rather than having them rewritten from an empty file.
            check_keys=keys,
            digests=False,
            draft_digests=False,
            digest_keys=[],
        )
        run = Run(
            id=uuid.uuid4(),
            project_id=project_id,
            kind=RunKind.citation_check,
            status=RunStatus.queued,
            options=options,
            base_run_id=base_run.id,
            target_node_id=node_id,
            target_node_previous_status=None,
            work_dir=base_run.work_dir,
            exit_code=None,
            error=None,
            cancel_requested=False,
            locked_by=None,
            heartbeat_at=None,
            queued_at=now,
            started_at=None,
            finished_at=None,
            total_tokens=None,
            total_cost_usd=None,
            started_by=started_by,
        )
        return await self._add_derived(run, choice)

    async def retry(self, run_id: uuid.UUID, *, started_by: uuid.UUID | None = None) -> Run:
        """Resume a `failed`/`cancelled` `full` run from its own `work_dir`
        (issue #124): a new `full` run, `options.resume=True`, sharing the
        old run's `work_dir` - exactly the `regenerate_node`/`export`
        pattern (new row, same directory, `base_run_id` pointing at the
        run being resumed), scoped to `full` only. The failed/cancelled row
        itself is left completely untouched - it stays the historical
        record of that attempt."""
        run = await self._get(run_id)

        blocker = await run_in_threadpool(retry_blocker, run)
        if blocker is not None:
            raise Conflict(blocker)

        await self._runs.lock_project_for_admission(run.project_id)
        lane = await self._runs.list_active_for_project(run.project_id)
        blocker = queue_admission_blocker(
            blocked_by_full_run=True,
            lane_runs=lane,
            cap=self._settings.max_queued_runs_per_project,
            llm_key_missing=await self._llm_key_missing(started_by),
        )
        if blocker is not None:
            raise _admission_conflict(blocker)

        project = await self._projects.get(run.project_id)
        if project is None:
            raise NotFound(f"project {run.project_id} does not exist")

        # Outline-drift guard (required, not optional - see issue #124):
        # `book_pipeline.py`'s own `--resume` short-circuit compares the
        # `input_sha256` recorded in `structure_graph.json` against the
        # current `book_input.txt`, and on a mismatch silently starts a
        # brand-new run from scratch at full LLM cost instead of resuming -
        # the worst possible outcome for a "resume" action. Since
        # `_prepare_work_dir` re-renders `book_input.txt` from the current
        # project/outline on every `full` run, any edit since this run
        # failed would trigger exactly that. `outline: "generate"` renders
        # only the project header (`include_outline=False`) regardless of
        # outline edits, so hashing it still catches a title/author/topic
        # edit - the only kind of drift that can matter when a retry
        # resumes the whole graph rather than one node.
        flat = await self._outline.list(run.project_id)
        outline_tree = build_tree(flat)
        include_outline = run.options.outline == "project"
        current_txt = SpecRenderer.render(project, outline_tree, include_outline=include_outline)
        current_sha256 = hashlib.sha256(current_txt.encode("utf-8")).hexdigest()
        stored_sha256 = await run_in_threadpool(_read_graph_input_sha256, run.work_dir)
        if stored_sha256 and stored_sha256 != current_sha256:
            raise Conflict("the project or outline has changed since this run; start a full run")

        # A `work_dir` with an already-`succeeded` sibling (the base run
        # itself, or an earlier retry of it) means the book is already
        # done there - `--resume` would skip every section and "succeed"
        # having regenerated nothing, the same wasted-run class as issue
        # #77.
        siblings = await self._runs.list_by_work_dir(run.work_dir)
        if any(sibling.id != run.id and sibling.status == RunStatus.succeeded for sibling in siblings):
            raise Conflict(
                f"run {run.id}'s work directory already has a succeeded run on it; "
                "nothing to resume"
            )

        choice = await self._derived_model(run, project, required=True)
        now = datetime.now(timezone.utc)
        options = dataclass_replace(
            run.options,
            resume=True,
            export_tex_only=False,
            prompt_modifier=None,
            llm_model=choice.model,
            citation_style=project.citation_style,
            extended_reviews=project.extended_reviews,
            ai_statement=project.ai_statement,
            digests=project.chapter_digests,
            draft_digests=False,
            digest_keys=[],
        )
        new_run = Run(
            id=uuid.uuid4(),
            project_id=run.project_id,
            kind=RunKind.full,
            status=RunStatus.queued,
            options=options,
            base_run_id=run.id,
            target_node_id=None,
            target_node_previous_status=None,
            work_dir=run.work_dir,
            exit_code=None,
            error=None,
            cancel_requested=False,
            locked_by=None,
            heartbeat_at=None,
            queued_at=now,
            started_at=None,
            finished_at=None,
            total_tokens=None,
            total_cost_usd=None,
            started_by=started_by,
        )
        created = await self._add_derived(new_run, choice)

        # `last_run_id` is deliberately left untouched, same reasoning as
        # `create()` (issue #66): this run hasn't succeeded yet. Only the
        # activity-ordering `updated_at` bump happens here.
        project.updated_at = now
        await self._projects.update(project, fields=("last_run_id",))
        return created


def retry_blocker(run: Run) -> str | None:
    """The 409 reason `POST /runs/{id}/retry` would raise for `run`'s
    *intrinsic* preconditions - `kind == full`, `status` terminal in a
    resumable way, work dir present, `structure_graph.json` present - or
    `None` if they all hold. Shared verbatim by `RunService.retry` (which
    layers its own transient/project-level guards - active run, outline
    drift, a succeeded sibling - on top as additional 409s) and
    `run_to_schema`'s `retryable` flag (issue #124), so the flag can never
    say "retryable" for a run the endpoint would actually reject on these
    grounds. Kind/status are checked before either `stat(2)` so a list of
    runs only pays the filesystem cost for `full` runs that are actually
    `failed`/`cancelled`."""
    if run.kind != RunKind.full:
        return "only a full run can be resumed; re-run regenerate/export instead"
    if run.status == RunStatus.succeeded:
        return f"run {run.id} succeeded; nothing to resume; use export/regenerate"
    if run.status in (RunStatus.queued, RunStatus.running):
        return f"run {run.id} is still active; cancel it first"
    work_dir = Path(run.work_dir)
    if not work_dir.is_dir():
        return f"run {run.id}'s work directory no longer exists; start a full run"
    if not (work_dir / book_command.OUT_DIRNAME / "structure_graph.json").is_file():
        return f"run {run.id} never produced a structure graph; start a full run"
    if not _read_graph_input_sha256(run.work_dir):
        # `book_pipeline.py`'s own `--resume` short-circuit needs
        # `graph.input_sha256` to decide whether it's safe to resume at
        # all - a graph missing it (e.g. the run died before finishing its
        # first write of the graph) makes the CLI itself refuse `--resume`
        # and silently rebuild the whole book from scratch at full LLM
        # cost, which is exactly the outcome the drift guard below exists
        # to prevent. Block it here too, rather than only catching drift
        # once there's a hash to compare against.
        return f"run {run.id}'s structure graph has no recorded input hash; start a full run"
    return None


def _ancestor_ids(node: OutlineNode, flat: list[OutlineNode]) -> set[uuid.UUID]:
    by_id = {n.id: n for n in flat}
    out: set[uuid.UUID] = set()
    current = by_id.get(node.parent_id) if node.parent_id else None
    while current is not None:
        out.add(current.id)
        current = by_id.get(current.parent_id) if current.parent_id else None
    return out


def queue_admission_blocker(
    *,
    blocked_by_full_run: bool,
    lane_runs: list[Run],
    cap: int,
    llm_key_missing: bool = False,
) -> str | None:
    """The 409 reason a new run should be refused given its project's
    current lane (`lane_runs`: every queued-or-running run for the project,
    from `RunRepository.list_active_for_project`, oldest first) and `cap`
    (`Settings.max_queued_runs_per_project`) - `None` if admission is
    allowed. Shared verbatim by every entry point that queues a new run
    (`create`, `regenerate_node`, `export`, `retry`, issue #134) so the
    admission table can't drift between them.

    `blocked_by_full_run` is the caller's own answer to "is the run I'm
    about to queue relative to a *fixed* base work directory/
    `project.last_run_id`, the way a later `full` run starting after it was
    queued would rewrite out from under it?" - `create`'s `full` run always
    reads the project/outline fresh when it *starts*
    (`GenerationService._prepare_work_dir`), so it passes `False` and is
    never blocked by anything already in the lane, only the cap.
    `regenerate_node`/`export` pass `True`. `retry` also passes `True` even
    though the run it creates is itself `kind == full`: unlike `create`'s
    run, a retry resumes a specific existing `work_dir` (`options.resume=
    True`, `base_run_id` pointing at the failed run) exactly the way
    `regenerate_section`/`export` do, so it's just as vulnerable to a
    later `full` run rewriting `project.last_run_id`/the outline out from
    under it, or to two retries of the same failed run racing to resume the
    same directory (issue #134 review). A queued/running `full` run in the
    lane always blocks a `blocked_by_full_run=True` request regardless of
    that flag - `run.kind == RunKind.full` covers a queued `retry` here too,
    the same way it covers a queued `create`.

    `llm_key_missing` (per-user LLM key) is the caller's answer to "is
    `LLM_KEY_POLICY` `required` and the starting user without a stored key?" - checked
    first, since no lane state makes such a request acceptable. Every entry point passes it,
    `export` included: an export run is a `--resume` run and can still generate pending
    sections, so it needs the user's key like any other run."""
    if llm_key_missing:
        return LLM_KEY_REQUIRED_MESSAGE
    if blocked_by_full_run and any(run.kind == RunKind.full for run in lane_runs):
        return (
            "a full run is queued or running for this project; wait for it to "
            "finish or cancel it"
        )
    queued = sum(1 for run in lane_runs if run.status == RunStatus.queued)
    if queued >= cap:
        return f"project's run queue is full ({cap} queued); wait for one to start or cancel one"
    return None


def _admission_conflict(blocker: str) -> Conflict:
    """The `Conflict` for a `queue_admission_blocker` reason - the per-user-key refusal
    additionally carries a machine-readable `code` so the web UI can send the user to
    their account settings instead of just showing text."""
    if blocker == LLM_KEY_REQUIRED_MESSAGE:
        return Conflict(blocker, code=LLM_KEY_REQUIRED_CODE)
    return Conflict(blocker)


def build_done_event(run: Run, seq: int) -> RunEvent:
    """The terminal SSE event both `GenerationService._emit_done` (a run
    the worker actually finished) and `RunService.cancel` (a `queued` run
    cancelled before the worker ever claimed it, see issue #63) append so
    `GET /runs/{id}/events/stream` has something to terminate on."""
    return RunEvent(
        seq=seq,
        ts=datetime.now(timezone.utc),
        level="error" if run.status == RunStatus.failed else "info",
        stage="done",
        message=f"Run {run.status.value}",
        payload={
            "status": run.status.value,
            "exitCode": run.exit_code,
            "error": run.error,
            "errorDetail": run.error_detail,
        },
    )


def _spec_sha256(project: Project, outline_tree: list[OutlineTree]) -> str:
    """sha256 of the spec `_prepare_work_dir` renders for an `outline: project` run."""
    text = SpecRenderer.render(project, outline_tree, include_outline=True)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _read_imported_spec_sha256(work_dir: str) -> str | None:
    path = Path(work_dir) / book_command.IMPORTED_SPEC_FILENAME
    try:
        value = path.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return value or None


def _read_imported_outline_version(work_dir: Path) -> int | None:
    try:
        return int((work_dir / book_command.IMPORTED_OUTLINE_VERSION_FILENAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _check_targets(nodes: list[OutlineNode], node_id: uuid.UUID | None) -> list[str]:
    """The cli keys of the sections a citation check of `node_id` (None: the
    book) checks, in outline order: the node itself when it is a section,
    else every section under it - those with Markdown text (`nodes`
    positioned)."""
    children: dict[uuid.UUID | None, list[OutlineNode]] = {}
    for node in nodes:
        children.setdefault(node.parent_id, []).append(node)
    for siblings in children.values():
        siblings.sort(key=lambda n: n.order_index)
    out: list[str] = []

    def walk(node: OutlineNode) -> None:
        below = children.get(node.id)
        if below:
            for child in below:
                walk(child)
        elif node.cli_key and (node.content_markdown or "").strip():
            out.append(node.cli_key)

    roots = children.get(None, []) if node_id is None else [n for n in nodes if n.id == node_id]
    for root in roots:
        walk(root)
    return out


def _vision_unavailable() -> str:
    """Why the engine would refuse to draft text alternatives on this deployment ("" when it
    would not): its own check (`engine.figures.describe._vision_key`) on the deployment's settings."""
    from engine.config import llm_settings_from_env  # noqa: PLC0415
    from engine.figures.describe import _vision_key  # noqa: PLC0415 - the engine's rule, not a copy

    try:
        settings = llm_settings_from_env(os.environ)
    except Exception as exc:  # noqa: BLE001 - a deployment the engine cannot read cannot draft
        return str(exc)[:200]
    return _vision_key(settings)[1]


def _write_section_texts(out_dir: Path, nodes: list[OutlineNode]) -> None:
    """Write each leaf's current text to its section file (`sections/<cliKey>.md`, `nodes`
    positioned); a leaf the user cleared gets an empty one. A leaf whose text is LaTeX (a legacy
    `--legacy-tex` run) is left alone."""
    parents = {node.parent_id for node in nodes if node.parent_id is not None}
    sections = out_dir / "sections"
    for node in nodes:
        text = node.content_markdown or ""
        if node.id in parents or not node.cli_key:
            continue
        if not text.strip() and (node.content_latex or "").strip():
            continue
        path = sections / f"{node.cli_key}.md"
        if _read_text_or_none(path) != text.strip():
            sections.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")


def _read_graph_input_sha256(work_dir: str) -> str | None:
    path = Path(work_dir) / book_command.OUT_DIRNAME / "structure_graph.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    value = str((data.get("graph") or {}).get("input_sha256") or "").strip()
    return value or None


async def sweep_stale_work_dirs(run_repository: RunRepository, retention_days: float) -> int:
    """Delete the work directories of runs idle for `retention_days`
    (uploaded artifacts already live in object storage, so nothing
    generated by the run is lost). Called by the worker alongside its
    stale-run requeue sweep. A run whose work directory is gone this way
    still exists in the database - `RunService.get` reports it via
    `resumable: false`.

    A `regenerate_section`/`export` run reuses its base run's `work_dir`
    verbatim, so this only ever deletes a directory once every run sharing
    it (base plus any regenerate/export built on it) is terminal and none
    of them finished after the cutoff - see `RunRepository.
    list_stale_work_dirs` (issue #64: this used to sweep per terminal *run*,
    which could `rmtree` a directory a still-running or newer sibling run
    was relying on)."""
    cutoff = datetime.now(timezone.utc) - timedelta(days=retention_days)
    stale_work_dirs = await run_repository.list_stale_work_dirs(cutoff)
    removed = 0
    for work_dir_str in stale_work_dirs:
        work_dir = Path(work_dir_str)
        if work_dir.is_dir():
            await run_in_threadpool(shutil.rmtree, work_dir, True)
            removed += 1
    return removed


async def sweep_orphaned_work_dirs(run_repository: RunRepository, runs_dir: str) -> int:
    """Remove any directory directly under `RUNS_DIR` that no `runs` row
    references at all, regardless of status (issue #57). `ProjectService.
    delete` soft-deletes a project now, so its `runs` rows (and their
    `work_dir`s) survive going forward - but a project hard-deleted before
    that fix landed already cascaded its `runs` rows away, permanently
    orphaning that project's (potentially hundreds of MB) work directories
    with nothing left in the database to ever find them by. Unlike
    `sweep_stale_work_dirs`, this doesn't wait out `retention_days`: a
    directory with zero referencing rows isn't "idle", it's unreferenced
    garbage the moment it's found - there's no in-flight run it could
    possibly still belong to."""
    runs_root = Path(runs_dir)
    if not runs_root.is_dir():
        return 0
    known = {
        str(Path(work_dir).resolve()) for work_dir in await run_repository.list_all_work_dirs()
    }
    removed = 0
    for entry in sorted(runs_root.iterdir()):
        if not entry.is_dir():
            continue
        if str(entry.resolve()) not in known:
            await run_in_threadpool(shutil.rmtree, entry, True)
            removed += 1
    return removed


def _staged_whole(path: Path, size_bytes: int) -> bool:
    """A source file already staged in full (issue #466: a reused work directory keeps it)."""
    try:
        return path.stat().st_size == size_bytes
    except OSError:
        return False


def _stage_bib_record(source_dir: Path, source: Source) -> None:
    """Issue #175: the source's bibliographic record as the engine's sidecar
    next to its staged file (`engine.bibliography.sidecar`); a stale one from
    an earlier attempt goes when the source has no record any more."""
    if source.citable_record is not None:
        write_sidecar(source_dir, source.citable_record, source.bib_status.value, source.bib_source)
    else:
        (source_dir / SIDECAR_NAME).unlink(missing_ok=True)


def _read_run_meta(work_dir: str) -> dict[str, Any] | None:
    path = Path(work_dir) / book_command.OUT_DIRNAME / "run_meta.json"
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _run_meta_belongs_to_this_attempt(
    run_meta: dict[str, Any] | None, started_at: datetime | None
) -> bool:
    """A `regenerate_section`/`export` run shares its base run's `work_dir`
    verbatim. If *this* run is cancelled or times out, the CLI subprocess is
    killed via SIGTERM/SIGKILL and never reaches the `finally` in
    `llm_usage.write_run_meta` that (re)writes `run_meta.json` - so the file
    still sitting there is whatever the base run (or an earlier attempt of
    this same run, before a stale-requeue) left behind. Nothing about
    `run_meta.json`'s own contents identifies which run wrote it (the CLI's
    `run_id` is an internal timestamp, unrelated to the API's `Run.id`), so
    the only way to tell it's stale is to compare when it was written
    against when *this* attempt actually started (issue #81) - a
    `run_meta.json` that finished before this attempt even claimed the run
    can't possibly be this attempt's own output. Attributing a stale file's
    totals/error to this run would double-count cost and misattribute a
    failure that was really the base run's."""
    if not run_meta or started_at is None:
        return False
    finished_at_raw = run_meta.get("finished_at")
    if not isinstance(finished_at_raw, str):
        return False
    try:
        finished_at = datetime.fromisoformat(finished_at_raw)
    except ValueError:
        return False
    if finished_at.tzinfo is None:
        finished_at = finished_at.replace(tzinfo=timezone.utc)
    return finished_at >= started_at


def _extract_totals(run_meta: dict[str, Any] | None) -> tuple[int | None, float | None]:
    if not run_meta:
        return None, None
    token_values = [v for v in (run_meta.get("token_totals") or {}).values() if isinstance(v, (int, float))]
    cost_values = [v for v in (run_meta.get("cost_totals_usd") or {}).values() if isinstance(v, (int, float))]
    total_tokens = int(sum(token_values)) if token_values else None
    total_cost = float(sum(cost_values)) if cost_values else None
    return total_tokens, total_cost


class GenerationService:
    """Worker-side execution of one `Run`: prepare its work directory, drive
    the CLI subprocess, and persist the outcome. `execute` never raises for
    an ordinary CLI failure (non-zero exit, missing project) - those become a
    `failed` run - it only propagates truly unexpected errors so the worker
    loop can log them and move on to the next run."""

    def __init__(
        self,
        run_repository: RunRepository,
        run_event_repository: RunEventRepository,
        run_queue: RunQueue,
        project_repository: ProjectRepository,
        outline_repository: OutlineRepository,
        source_repository: SourceRepository,
        file_repository: FileRepository,
        file_storage: FileStorage,
        run_artifact_repository: RunArtifactRepository,
        settings: Settings,
        *,
        drain_poll_interval_s: float = _DRAIN_POLL_INTERVAL_S,
        worker_id: str | None = None,
        user_repository: UserRepository | None = None,
        comment_repository: CommentRepository | None = None,
        figure_repository: SourceFigureRepository | None = None,
        renew_lease: LeaseRenewer | None = None,
        access_repository: AccessRepository | None = None,
        notifier: Notifier | None = None,
        provenance: ProvenanceRepository | None = None,
        digests: DigestRepository | None = None,
    ) -> None:
        # Issue #449: chapter digests a run drafts are imported into, and an export prints;
        # None = neither (tests driving `execute` directly).
        self._digests = digests
        # Issue #383: tells whoever started the run that it ended; None = nobody is told.
        self._notifier = notifier
        # Issue #384: the reads an export's statement of AI use is written from; None = no
        # statement (tests driving `execute` directly).
        self._provenance = provenance
        # Issue #341: whether the run's starter may still start runs in the project
        # (`_check_starter`); None = not checked (tests driving `execute` directly).
        self._access = access_repository
        self._runs = run_repository
        self._events = run_event_repository
        self._queue = run_queue
        # Issue #187: figures mined at upload, staged next to each source as
        # the engine's `.figures/` sidecar; None = the engine mines them itself.
        self._figures = figure_repository
        self._projects = project_repository
        self._outline = outline_repository
        self._sources = source_repository
        self._files = file_repository
        self._storage = file_storage
        self._artifacts = run_artifact_repository
        self._settings = settings
        self._drain_poll_interval_s = drain_poll_interval_s
        # Identifies this `GenerationService` to the `heartbeat`/`finalize`/
        # `release` compare-and-set checks below as the worker slot that
        # holds (or held) this run's lease - `None` for callers that drive
        # `execute` directly against an unclaimed run (most unit tests),
        # which keeps their previous unconditional-while-`running`
        # behavior. The real worker (`api/worker/__main__.py`) always
        # passes the same id it claimed the run with.
        self._worker_id = worker_id
        # Issue #197: renews the lease from the claim to the outcome, beside
        # the run's work (`_keep_lease`); None = a run that holds no lease
        # (tests driving `execute` against an unclaimed run).
        self._renew_lease = renew_lease
        self._lease_lost = asyncio.Event()
        # Set by `_prepare_regenerate` for a `regenerate_section` run, so
        # `_rollback_regenerate` (from `_fail`/`_finalize`) knows which
        # `regen_history/` backups are this attempt's own (issue #58).
        self._regenerate_cli_key: str | None = None
        # Whether this attempt launched the CLI subprocess yet. `_fail` only uploads `out/`
        # artifacts when it did: export/regenerate/retry runs share their base run's work_dir, so
        # an early failure (e.g. no usable LLM key) would otherwise attach the *base* run's
        # output to this failed run.
        self._cli_started = False
        # Resolves `run.started_by` to their stored per-user LLM key (per-user LLM key).
        self._users = user_repository
        # Issue #182: reviewer issues become `review` cards and existing cards
        # follow rewritten text (`graph_import`); None = cards are skipped.
        self._comments = comment_repository

    async def _resolve_user_llm_key(self, run: Run) -> tuple[str, str, int] | None:
        """`(plain key, last4, concurrency)` for the user who started `run`, or `None` when the
        run should use the deployment key. Raises `_LlmKeyUnavailable` (a user-facing message)
        when the run cannot proceed: policy `required` with no usable key (the policy may have
        changed since queueing; a deactivated user counts as having none), or a stored key that
        no longer decrypts - never a silent fallback to the shared key. Every run kind is
        treated alike (an export run is a `--resume` run and can still generate sections). With
        the feature disabled (no encryption key) stored keys are never looked at.

        The gateway limits parallel requests per *key*, so `LLM_USER_KEY_CONCURRENCY` is split
        across this user's other currently-`running` runs (any project): the budget is
        `max(1, N // (others + 1))`. Runs already in flight keep the value they started with,
        so over-subscription is possible: the earlier run keeps its full budget until it finishes, and
        the engine's adaptive limiter backs off on 429 responses."""
        cipher = LlmKeyCipher.from_settings(self._settings)
        if cipher is None:
            return None
        user = None
        if run.started_by is not None and self._users is not None:
            user = await self._users.get_by_id(run.started_by)
        encrypted = user.llm_api_key_encrypted if user is not None and user.is_active else None
        if not encrypted:
            if self._settings.llm_key_policy == "required":
                raise _LlmKeyUnavailable(LLM_KEY_REQUIRED_MESSAGE)
            return None
        try:
            plain = cipher.decrypt(encrypted)
        except LlmKeyDecryptError as exc:
            raise _LlmKeyUnavailable(LLM_KEY_UNDECRYPTABLE_MESSAGE) from exc
        others = await self._runs.count_running_for_user(user.id, exclude_run_id=run.id)
        concurrency = max(1, self._settings.llm_user_key_concurrency // (others + 1))
        return plain, (user.llm_api_key_last4 or ""), concurrency

    async def execute(self, run: Run, *, shutdown_event: asyncio.Event | None = None) -> Run:
        """Drive one claimed run to its outcome. `shutdown_event` set (the worker got SIGTERM)
        hands the run back to the queue without using up an attempt, in preparation as while the
        CLI runs; the lease is renewed throughout (issue #197)."""
        self._lease_lost = asyncio.Event()
        self._cli_started = False
        shutdown = shutdown_event if shutdown_event is not None else asyncio.Event()
        keeper = (
            asyncio.create_task(self._keep_lease(run), name=f"run-lease-{run.id}")
            if self._renew_lease is not None
            else None
        )
        try:
            return await self._execute(run, shutdown)
        finally:
            if keeper is not None:
                keeper.cancel()
                await asyncio.gather(keeper, return_exceptions=True)

    async def _keep_lease(self, run: Run) -> None:
        """Renew the run's lease until cancelled; a rejected renewal (`requeue_stale` handed the
        run to another worker) sets `_lease_lost` and ends the loop."""
        assert self._renew_lease is not None
        interval_s = self._settings.worker_stale_s / _LEASE_RENEWALS_PER_STALE_PERIOD
        while True:
            await asyncio.sleep(interval_s)
            try:
                # Bounded: a renewal hanging on a dead connection must not stop the next ones.
                renewed = await asyncio.wait_for(self._renew_lease(run.id, self._worker_id), timeout=interval_s)
            except Exception:  # noqa: BLE001 - a DB hiccup or a timeout; the next renewal retries
                logger.exception("run %s: lease renewal failed", run.id)
                continue
            if not renewed:
                self._lease_lost.set()
                return

    async def _execute(self, run: Run, shutdown: asyncio.Event) -> Run:
        project = await self._projects.get(run.project_id)
        if project is None:
            return await self._fail(run, "project no longer exists")
        if run.cancel_requested:
            # Cancelled while running, then its worker died and
            # `requeue_stale` handed it back: finish the cancel instead of
            # starting the CLI again.
            return await self._end(run, RunStatus.cancelled, "run was cancelled", project)
        lost_attempts = run.attempts - 1  # this claim counted one already
        if not attempts_left(lost_attempts, self._settings.run_max_attempts):
            # Every earlier claim ended with its worker gone (a stale
            # heartbeat, not a release or an outcome): the run kills its
            # worker, so another attempt would only loop (issue #179).
            logger.warning("run %s: worker lost %s times; failing it", run.id, lost_attempts)
            return await self._fail(
                run, f"the worker stopped {lost_attempts} times while running this run (out of memory?)", project
            )
        try:
            user_llm_key = await self._unless_interrupted(self._prepare(run, project), shutdown)
            # `run.options.llm_model` is only ever unset for a run row persisted before issue
            # #128 (`_run_options_from_json`'s dataclass-default tolerance) - fall back to the
            # project's current model rather than letting `book_command.build_command` see
            # `None` and leave whatever `AUTOGENBOOK_LLM_MODEL` the worker process happened to
            # inherit unset for this run.
            effective_options = (
                run.options
                if run.options.llm_model
                else dataclass_replace(run.options, llm_model=project.llm_model)
            )
            argv, env, cwd = book_command.build_command(
                run.work_dir,
                effective_options,
                self._settings,
                author=", ".join(project.authors),
                llm_api_key=user_llm_key[0] if user_llm_key else None,
                concurrency=user_llm_key[2] if user_llm_key else await self._shared_key_concurrency(run),
            )
            if user_llm_key is not None:
                await self._emit_user_key_event(run, user_llm_key[1], user_llm_key[2])
            self._cli_started = True
            exit_code, timed_out = await self._run_subprocess_and_drain(
                run, argv, env, cwd, shutdown_event=shutdown
            )
            if shutdown.is_set() or self._lease_lost.is_set():
                # The CLI subprocess was already SIGTERM'd (via `should_cancel`).
                raise _Interrupted
            return await self._finalize(
                run, exit_code, project, timed_out=timed_out, own_key=user_llm_key is not None
            )
        except _Interrupted:
            # Outside the handlers below on purpose: a failed hand-back must not fail the run
            # (the worker logs it, and `requeue_stale` requeues the run).
            return await self._interrupted(run)
        except _RunRefused as exc:
            # A user-facing refusal, not a crash: no traceback, message stored as-is.
            logger.warning("run %s: %s", run.id, exc)
            return await self._fail(run, str(exc), project)
        except Exception as exc:  # noqa: BLE001 - any prep/run/finalize failure -> failed run
            if self._lease_lost.is_set():
                # Not ours to fail (nor to roll a regenerate back in a work
                # dir the new owner uses): the worker holding the lease now
                # decides the outcome.
                logger.warning("run %s: failed after losing its lease: %s", run.id, exc)
                try:
                    await self._runs.rollback()
                except Exception:  # noqa: BLE001 - `_interrupted` only reads the run
                    logger.exception("run %s: rollback after losing the lease failed", run.id)
                return await self._interrupted(run)
            logger.exception("run %s failed before/while executing the CLI", run.id)
            # A failed commit (e.g. `append_batch` hitting a duplicate
            # `seq` on a re-claimed run, see `_run_subprocess_and_drain`'s
            # `start_seq`) leaves the shared session in SQLAlchemy's
            # "pending rollback" state; every subsequent statement on it -
            # including `_fail`'s own `update()` - would raise
            # `PendingRollbackError` and leave the run stuck `running`
            # forever, getting re-claimed and re-executed (new CLI, new
            # LLM spend) every `WORKER_STALE_S`. Roll back first so `_fail`
            # can actually persist a terminal status.
            await self._runs.rollback()
            return await self._fail(run, _sanitize_run_error(str(exc)), project)

    async def _unless_interrupted(self, work: Coroutine[Any, Any, _T], shutdown: asyncio.Event) -> _T:
        """`work`'s result, unless the worker starts shutting down or loses the lease first:
        then `work` is cancelled and `_Interrupted` raised (issue #197). Preparation can take
        long (a large source on a slow object store) and runs no CLI whose `should_cancel`
        would notice either."""
        task = asyncio.create_task(work)
        watchers = [asyncio.create_task(shutdown.wait()), asyncio.create_task(self._lease_lost.wait())]
        try:
            await asyncio.wait({task, *watchers}, return_when=asyncio.FIRST_COMPLETED)
        except asyncio.CancelledError:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            raise
        finally:
            for watcher in watchers:
                watcher.cancel()
            await asyncio.gather(*watchers, return_exceptions=True)
        if task.done() and not (shutdown.is_set() or self._lease_lost.is_set()):
            return task.result()  # re-raises: a preparation failure fails the run
        if not task.done():
            task.cancel()
        # Retrieved, so a failure that coincided with the interruption is not left unobserved.
        await asyncio.gather(task, return_exceptions=True)
        try:
            # The cancelled step may have left a statement half-done on the run's session.
            await self._runs.rollback()
        except Exception:  # noqa: BLE001 - `_interrupted` still gets its chance
            logger.exception("rollback after an interrupted preparation failed")
        raise _Interrupted

    async def _interrupted(self, run: Run) -> Run:
        """The worker is shutting down or lost the run's lease, mid-preparation or with the CLI
        torn down: hand the run back to the queue (an attempt that does not count), or leave it
        to the worker that holds the lease now."""
        if self._lease_lost.is_set():
            # `requeue_stale` already reassigned this run to another worker
            # while we were still executing it - the new owner is
            # responsible for finalizing it now, not us; writing our own
            # outcome here would race (and could clobber) theirs.
            logger.warning(
                "run %s: lost worker lease mid-execution; abandoning without finalizing",
                run.id,
            )
            current = await self._runs.get(run.id)
            return current if current is not None else run
        # The worker container is stopping: hand the run back to the queue
        # right away instead of leaving it `running` until `WORKER_STALE_S`
        # elapses and `requeue_stale` reclaims it (issue #52).
        return await self._release_for_shutdown(run)

    async def _check_starter(self, run: Run) -> None:
        """Refuse a run whose starter may no longer start runs in the project (issue
        #341): they left, were removed or became a reviewer/reader after queueing it.
        Runs without a recorded starter (legacy) and observe mode are not checked."""
        if self._access is None or run.started_by is None or self._settings.project_access == "observe":
            return
        role = await self._access.role(run.started_by, run.project_id)
        if role is None or Capability.run not in ROLE_CAPABILITIES[role]:
            raise _RunRefused(STARTER_LOST_ACCESS_MESSAGE)

    async def _prepare(self, run: Run, project: Project) -> tuple[str, str, int] | None:
        """Everything before the CLI starts: the starter's right to run (`_check_starter`),
        the work directory for the run's kind and the user's LLM key
        (`_resolve_user_llm_key`), which is returned."""
        await self._check_starter(run)
        user_llm_key = await self._resolve_user_llm_key(run)
        if run.kind != RunKind.export:
            # Only an export of the current text carries the statement (issue #384); never a
            # file an earlier export left in this work directory.
            stale = Path(run.work_dir) / book_command.AI_USE_FILENAME
            await run_in_threadpool(stale.unlink, missing_ok=True)
        if run.kind == RunKind.full:
            if run.options.resume and run.base_run_id is not None:
                # A retry (issue #124): closes the TOCTOU window
                # between `RunService.retry` validating the work dir
                # and this worker actually claiming the run -
                # `sweep_stale_work_dirs` could have `rmtree`'d it in
                # between. Without this check, `_prepare_work_dir`
                # below would silently `mkdir` a fresh directory and
                # the "resume" would become a full-cost run with no
                # warning.
                work_dir = Path(run.work_dir)
                graph_path = work_dir / book_command.OUT_DIRNAME / "structure_graph.json"
                resumable = await run_in_threadpool(
                    lambda: work_dir.is_dir() and graph_path.is_file()
                )
                if not resumable:
                    raise RuntimeError(
                        "work directory no longer exists; start a full run"
                    )
            flat_nodes = await self._outline.list(run.project_id)
            outline_tree = build_tree(flat_nodes)
            await self._prepare_work_dir(run, project, outline_tree)
            if run.options.outline == "project":
                await self._write_alts(run, project)
            if run.options.digests and run.options.outline == "project":
                # Keyed by the outline the run is built from: the engine keeps a person's digest as
                # it is (prints it, never redrafts it) and drafts the others' chapters it writes.
                await self._write_digests(run, project, flat_nodes)
            if run.options.resume:
                # `--resume` reads the previous attempt's
                # `structure_graph.json`, not the `book_structure.json`
                # just rewritten - carry current source scopes and
                # content locks (issue #113) into it.
                await self._sync_kb_scopes(run, flat_nodes)
                await self._sync_content_locks(run, flat_nodes)
            await self._download_sources(run)
        elif run.kind == RunKind.regenerate_section:
            await self._prepare_regenerate(run)
            if run.options.digests:
                # The other chapters' digests as the authors have them: the regenerated chapter's
                # new draft keeps their definitions.
                await self._write_digests(run, project)
        elif run.kind == RunKind.export:
            await self._prepare_export(run)
        elif run.kind == RunKind.plan:
            await self._prepare_plan(run, project)
        elif run.kind == RunKind.citation_check:
            await self._prepare_citation_check(run, project)
        elif run.kind == RunKind.digest:
            await self._prepare_digest(run, project)
        elif run.kind == RunKind.alt_text:
            await self._prepare_alt_texts(run, project)
        else:  # pragma: no cover - exhaustive over RunKind
            raise ValueError(f"unknown run kind: {run.kind!r}")
        return user_llm_key

    async def _outline_unchanged_since_import(self, project: Project, work_dir: Path) -> bool:
        """The outline still has the structure the last full run's import left in `work_dir`
        (issue #236): the project's latest imported run works there and no node was inserted,
        deleted or moved since (`outline_version` is bumped by exactly those, not by renames or
        text edits). Then each node's position is the key of its node in that run's graph."""
        if project.last_run_id is None:
            return False
        last = await self._runs.get(project.last_run_id)
        if last is None or Path(last.work_dir) != work_dir:
            return False
        recorded = await run_in_threadpool(_read_imported_outline_version, work_dir)
        return recorded is not None and recorded == project.outline_version

    async def _emit_setup_warning(self, run: Run, message: str) -> None:
        logger.warning("run %s: %s", run.id, message)
        next_seq = await self._events.max_seq(run.id) + 1
        await self._events.append_batch(
            run.id,
            [
                RunEvent(
                    seq=next_seq,
                    ts=datetime.now(timezone.utc),
                    level="warning",
                    stage="setup",
                    message=message,
                    payload={},
                )
            ],
        )

    async def _shared_key_concurrency(self, run: Run) -> int | None:
        """`AUTOGENBOOK_CONCURRENCY` for a run on the shared deployment key: the deployment's
        budget split across the shared-key runs `running` right now (`max(1, N // (others +
        1))`), since the gateway limits parallel requests per key and every worker replica can
        run one. None (the CLI's default) when the deployment sets no budget."""
        budget = self._settings.autogenbook_concurrency
        if budget is None:
            return None
        others = await self._runs.count_running_on_shared_key(
            exclude_run_id=run.id, user_keys=LlmKeyCipher.from_settings(self._settings) is not None
        )
        return max(1, budget // (others + 1))

    async def _emit_user_key_event(self, run: Run, last4: str, concurrency: int) -> None:
        """Records (event + log line) that this run executes with its user's own key -
        only the last four characters, never the key. `env` itself is never logged
        anywhere (`subprocess_runner.run` only passes it to `Popen`)."""
        suffix = f" ending in {last4}" if last4 else ""
        logger.info("run %s: using the starting user's own LLM API key%s", run.id, suffix)
        next_seq = await self._events.max_seq(run.id) + 1
        await self._events.append_batch(
            run.id,
            [
                RunEvent(
                    seq=next_seq,
                    ts=datetime.now(timezone.utc),
                    level="info",
                    stage="setup",
                    message=(
                        f"Using the starting user's own LLM API key{suffix} "
                        f"(concurrency {concurrency})"
                    ),
                    payload={
                        "llmKeySource": "user",
                        "llmKeyLast4": last4 or None,
                        "concurrency": concurrency,
                    },
                )
            ],
        )

    async def _prepare_work_dir(
        self, run: Run, project: Project, outline_tree: list[OutlineTree]
    ) -> None:
        work_dir = Path(run.work_dir)
        include_outline = run.options.outline == "project"
        txt = SpecRenderer.render(project, outline_tree, include_outline=include_outline)
        structure = None
        locked_sections: dict[str, str] = {}
        if run.options.outline == "project":
            # Issue #113: content-locked leaves ship their text from the
            # database into this run's own work dir, so a lock keeps working
            # after `sweep_stale_work_dirs` has GC'd every earlier run.
            # `outline == "generate"` sends no outline at all, so locks are
            # inapplicable there.
            structure = StructureBuilder.build(
                project,
                outline_tree,
                lock_nodes=not run.options.allow_subdivision,
                include_locked_content=True,
            )
            locked_sections = locked_section_files(outline_tree)
        # Local disk writes, kept off the event loop (same reasoning as
        # `_run_subprocess_and_drain`'s `run_in_threadpool` below): with
        # `WORKER_CONCURRENCY > 1` every slot shares one event loop, and a
        # blocking write here would stall every other slot's drain loop
        # (heartbeat, event flushing, cancellation) until it returns.
        await run_in_threadpool(
            self._write_work_dir_sync, work_dir, txt, structure, locked_sections
        )

    async def _prepare_plan(self, run: Run, project: Project) -> None:
        """A `plan` run (issue #185): the spec (with the outline as
        `book_structure.json` for a one-node proposal), the author's draft -
        else, for a whole-outline proposal, the current outline - as the hint
        the planner builds on, and the sources."""
        flat_nodes = await self._outline.list(run.project_id)
        if run.target_node_id is not None:
            # The node's position now, not when the run was queued: the outline
            # may have been edited in between (a plan run does not lock it).
            positioned = {n.id: n for n in assign_positions(flat_nodes)}
            node = positioned.get(run.target_node_id)
            if node is None:
                raise RuntimeError("the section to propose for no longer exists")
            run.options = dataclass_replace(run.options, plan_node_key=node.cli_key)
        outline_tree = build_tree(flat_nodes)
        await self._prepare_work_dir(run, project, outline_tree)
        # A requeued attempt must not serve the previous attempt's proposal.
        stale = Path(run.work_dir) / book_command.OUT_DIRNAME / "plan.json"
        await run_in_threadpool(stale.unlink, missing_ok=True)
        hint = run.options.plan_hint
        if not hint and run.options.plan_node_key is None and outline_tree:
            hint = render_outline(outline_tree)
        if hint:
            path = Path(run.work_dir) / book_command.PLAN_HINT_FILENAME
            await run_in_threadpool(path.write_text, hint, encoding="utf-8")
        await self._download_sources(run)

    @staticmethod
    def _write_work_dir_sync(
        work_dir: Path,
        txt: str,
        structure: dict[str, Any] | None,
        locked_sections: dict[str, str] | None = None,
    ) -> None:
        work_dir.mkdir(parents=True, exist_ok=True)
        (work_dir / book_command.INPUT_FILENAME).write_text(txt, encoding="utf-8")
        if structure is not None:
            # A relative `-j` resolves against `out_dir`, not `work_dir`
            # (`autogenbook/pipelines/book_pipeline.py:229-232`), so the
            # pre-rendered structure has to live at
            # `work_dir/out/book_structure.json` - anywhere else and the CLI
            # silently fails to find it and falls back to LLM-structuring
            # the TXT input instead.
            out_dir = work_dir / book_command.OUT_DIRNAME
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / book_command.BOOK_STRUCTURE_FILENAME).write_text(
                json.dumps(structure, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            # Same `out_dir`-relative convention as `content_file` in the
            # structure above (issue #113).
            GenerationService._write_locked_sections_sync(out_dir, locked_sections or {}, [])

    @staticmethod
    def _write_locked_sections_sync(
        out_dir: Path, files: dict[str, str], stale: list[str]
    ) -> None:
        """Materialise `files` (out_dir-relative path -> text) and delete
        `stale` ones - both only ever under `locked_sections/`, guarded here
        so a malformed graph can never make this delete anything else."""
        locked_dir = (out_dir / LOCKED_SECTIONS_DIRNAME).resolve()
        for relative_path in stale:
            target = (out_dir / relative_path).resolve()
            if target.parent == locked_dir:
                target.unlink(missing_ok=True)
        for relative_path, content in files.items():
            target = out_dir / relative_path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")

    async def _sync_kb_scopes(self, run: Run, flat_nodes: list[OutlineNode]) -> None:
        graph_path = Path(run.work_dir) / book_command.OUT_DIRNAME / "structure_graph.json"
        if not await run_in_threadpool(graph_path.is_file):
            return
        graph_data = await run_in_threadpool(
            lambda: json.loads(graph_path.read_text(encoding="utf-8"))
        )
        if sync_kb_scopes_into_graph(graph_data, assign_positions(flat_nodes)):
            await run_in_threadpool(self._write_json_sync, graph_path, graph_data)

    async def _sync_content_locks(self, run: Run, flat_nodes: list[OutlineNode]) -> None:
        """Retry (issue #124) twin of the regenerate path's lock sync below:
        carry the outline's current content locks (issue #113) into the
        reused `structure_graph.json` and (re)write / delete their files."""
        out_dir = Path(run.work_dir) / book_command.OUT_DIRNAME
        graph_path = out_dir / "structure_graph.json"
        if not await run_in_threadpool(graph_path.is_file):
            return
        graph_data = await run_in_threadpool(
            lambda: json.loads(graph_path.read_text(encoding="utf-8"))
        )
        changed, files, stale = sync_content_locks_into_graph(
            graph_data, assign_positions(flat_nodes)
        )
        await run_in_threadpool(self._write_locked_sections_sync, out_dir, files, stale)
        if changed:
            await run_in_threadpool(self._write_json_sync, graph_path, graph_data)

    async def _prepare_regenerate(self, run: Run) -> None:
        """`regenerate_section`: reuse the base run's work directory as-is,
        but delete the target section's Markdown so the CLI's `--resume`
        regenerates only that one leaf, and (if a prompt modifier was given)
        rewrite its `summary` in `structure_graph.json` - the field
        `book_builder.py:generate_contents` sends the writer agent as
        `section_summary`.
        """
        work_dir = Path(run.work_dir)
        if not work_dir.is_dir():
            raise RuntimeError("work directory no longer exists; start a full run")
        out_dir = work_dir / book_command.OUT_DIRNAME
        graph_path = out_dir / "structure_graph.json"
        input_path = work_dir / book_command.INPUT_FILENAME
        if not graph_path.is_file() or not input_path.is_file():
            raise RuntimeError(
                "work directory is missing its base run's outputs; start a full run"
            )

        graph_data, current_sha256 = await run_in_threadpool(
            self._load_graph_and_input_sha256_sync, graph_path, input_path
        )
        stored_sha256 = str((graph_data.get("graph") or {}).get("input_sha256") or "").strip()
        if stored_sha256 and stored_sha256 != current_sha256:
            raise RuntimeError("the outline changed since the base run; start a full run")

        flat_nodes = await self._outline.list(run.project_id)
        project_now = await self._projects.get(run.project_id)
        if project_now is not None:
            await self._write_alts(run, project_now)  # issue #459: only the authors' current texts print
        positioned = {node.id: node for node in assign_positions(flat_nodes)}
        node = positioned.get(run.target_node_id) if run.target_node_id else None
        if node is None or not node.cli_key:
            raise RuntimeError("target outline node no longer exists; start a full run")
        cli_key = node.cli_key
        # Stashed so `_rollback_regenerate` (called from `_fail`/`_finalize`
        # if this run doesn't succeed) knows which backups under
        # `regen_history/` belong to *this* attempt, without having to
        # re-derive `cli_key` from the outline at that point (issue #58).
        self._regenerate_cli_key = cli_key

        # Snapshot both the section content and the whole `structure_graph.
        # json` *before* mutating either - if the CLI then fails or is
        # cancelled, `_rollback_regenerate` restores both from here so the
        # base work dir ends up exactly as it was before this run touched
        # it, instead of permanently missing a section and carrying a
        # leftover prompt-modifier trailer into every later `export`/
        # `regenerate` on the same work dir (issue #58).
        await run_in_threadpool(
            self._backup_before_regenerate_sync, out_dir, graph_path, cli_key, str(run.id)
        )

        # `content_file_path` still points at the file just deleted above -
        # clear it so `subprocess_runner`'s graph-watcher (seeded from
        # whatever nodes already have it set, to avoid re-announcing every
        # section a `--resume` run *isn't* touching) doesn't mistake this
        # node for already-done too and skip emitting its `"section"` event
        # once the CLI regenerates it.
        graph_changed = False
        cli_node = (graph_data.get("nodes") or {}).get(cli_key)
        if cli_node is not None and cli_node.get("content_file_path"):
            cli_node["content_file_path"] = ""
            graph_changed = True
        if run.options.prompt_modifier and cli_node is not None:
            # Strip any trailer a *previous* regenerate on this same node
            # left behind before appending this attempt's - otherwise every
            # subsequent regenerate stacks another "Writing instructions:"
            # line onto the graph's copy of the summary (issue #58).
            base_summary = graph_import._strip_synthesized_writing_instructions(
                str(cli_node.get("summary") or "")
            )
            modifier_line = f"Writing instructions: {run.options.prompt_modifier}"
            cli_node["summary"] = (
                f"{base_summary}\n\n{modifier_line}" if base_summary else modifier_line
            )
            graph_changed = True
        if sync_kb_scopes_into_graph(graph_data, list(positioned.values())):
            graph_changed = True
        # Issue #113: the target itself can't be locked (`RunService.
        # regenerate_node` 409s), but a node *unlocked* since the base run
        # would otherwise still carry the base run's `content_locked` here,
        # and every other node's lock/text may have changed too.
        lock_changed, locked_files, stale_locked = sync_content_locks_into_graph(
            graph_data, list(positioned.values())
        )
        await run_in_threadpool(
            self._write_locked_sections_sync, out_dir, locked_files, stale_locked
        )
        if lock_changed:
            graph_changed = True
        if graph_changed:
            await run_in_threadpool(self._write_json_sync, graph_path, graph_data)

        await self._download_sources(run, keep_files=True)

    async def _prepare_export(self, run: Run) -> None:
        """`export`: reuse the base run's work directory - no section is
        deleted, so `--resume` skips every leaf and the CLI only (re)builds
        the Markdown and the requested `.tex`/`.pdf` - with every section's
        text as the editor has it now (issue #236)."""
        work_dir = Path(run.work_dir)
        if not work_dir.is_dir():
            raise RuntimeError("work directory no longer exists; start a full run")
        out_dir = work_dir / book_command.OUT_DIRNAME
        if not (out_dir / "structure_graph.json").is_file():
            raise RuntimeError(
                "work directory is missing its base run's outputs; start a full run"
            )
        # The references and figures are assembled again: with the sources as they are now.
        await self._download_sources(run, keep_files=True)
        # And the sections with their text as it is now: the base run's files are only its
        # first draft of what users have edited since (issue #236) - when the outline still
        # maps onto the base run's graph node for node.
        project = await self._projects.get(run.project_id)
        facts = work_dir / book_command.AI_USE_FILENAME
        await run_in_threadpool(facts.unlink, missing_ok=True)
        if project is not None and await self._outline_unchanged_since_import(project, work_dir):
            flat_nodes = await self._outline.list(run.project_id)
            await self._sync_content_locks(run, flat_nodes)
            await run_in_threadpool(_write_section_texts, out_dir, assign_positions(flat_nodes))
            if run.options.digests:
                await self._write_digests(run, project, flat_nodes)
            await self._write_alts(run, project)
            if run.options.ai_statement and self._provenance is not None:
                if Path(str(self._settings.cli_entrypoint)).name == "main.py":
                    await self._emit_setup_warning(
                        run, "The statement of AI use is left out: this deployment's CLI does not write it."
                    )
                else:
                    try:
                        await self._write_ai_use(run, flat_nodes, facts)
                    except Exception:  # noqa: BLE001 - the export goes on without the statement
                        logger.exception("run %s: the facts of the AI-use statement could not be built", run.id)
                        await self._runs.rollback()  # a failed read leaves the shared session usable
                        await self._emit_setup_warning(
                            run, "The statement of AI use is left out: its facts could not be read."
                        )
        else:
            await self._emit_setup_warning(
                run,
                "The outline changed since the base run (or a later run replaced it): "
                "exported as the base run wrote it, without later edits. Start a full run to export them.",
            )
            # Text alternatives belong to the figures, not to the outline: the current ones still apply.
            await self._write_alts(run, project)
            if run.options.digests:
                # The authors' digests cannot be matched to this text: none rather than the wrong ones.
                run.options = dataclass_replace(run.options, digests=False)
                # Issue #484: said only when there is something to leave out.
                if self._digests is not None and await self._digests.list(run.project_id):
                    await self._emit_setup_warning(run, "The chapter summaries and the glossary are left out of this export.")
            if run.options.ai_statement:
                await self._emit_setup_warning(
                    run, "The statement of AI use is left out: this export is not of the current text."
                )

    async def _write_ai_use(self, run: Run, flat_nodes: list[OutlineNode], path: Path) -> None:
        """The facts of the export's statement of AI use (issue #384), from the project's record."""
        assert self._provenance is not None
        sources = await self._sources.list_all(run.project_id)
        files = await self._files.get_many([s.file_id for s in sources if s.file_id is not None])
        named = [(s, files[s.file_id].filename) for s in sources if s.file_id in files]
        record = await build_record(self._provenance, run.project_id, flat_nodes, named)
        facts = record.facts
        if run.options.digests and self._digests is not None:
            # The export prints the chapters' digests: the statement counts them (issue #449).
            drafted, edited = await digest_facts(self._digests, run.project_id, flat_nodes)
            facts = dataclass_replace(facts, digests=drafted, digests_edited=edited)
        data = json.dumps(dataclass_asdict(facts), ensure_ascii=False, indent=1)
        await run_in_threadpool(path.write_text, data, encoding="utf-8")

    async def _prepare_citation_check(self, run: Run, project: Project) -> None:
        """`citation_check`: the base run's work directory with every
        section's text as the editor has it now (as an export writes it), and
        beside it the hash of each checked section's text - the import writes
        back only what was checked on a text that is still there."""
        work_dir = Path(run.work_dir)
        out_dir = work_dir / book_command.OUT_DIRNAME
        if not (out_dir / "structure_graph.json").is_file():
            raise RuntimeError("work directory is missing its base run's outputs; start a full run")
        if not await self._outline_unchanged_since_import(project, work_dir):
            raise RuntimeError("the outline changed since the last run; start a full run")
        flat = assign_positions(await self._outline.list(run.project_id))
        keys = set(run.options.check_keys or _check_targets(flat, None))
        # A section cleared since the check was queued is not checked: it keeps its cards.
        checked = {
            node.cli_key: content_hash(node.content_markdown or "")
            for node in flat
            if node.cli_key in keys and (node.content_markdown or "").strip()
        }

        def write() -> None:
            _write_section_texts(out_dir, flat)
            (out_dir / book_command.CHECKED_TEXTS_FILENAME).write_text(
                json.dumps(checked, ensure_ascii=False), encoding="utf-8"
            )

        await run_in_threadpool(write)

    async def _write_digests(self, run: Run, project: Project, flat_nodes: list[OutlineNode] | None = None) -> None:
        """The authors' current chapter digests into the run's `out/digests.json` (issue #449)."""
        if self._digests is None:
            return
        flat = assign_positions(flat_nodes if flat_nodes is not None else await self._outline.list(run.project_id))
        current = await self._digests.list(run.project_id)
        out_dir = Path(run.work_dir) / book_command.OUT_DIRNAME
        language = digest_language(project, flat)
        await run_in_threadpool(lambda: write_digests_file(out_dir, flat, current, language=language))

    async def _prepare_digest(self, run: Run, project: Project) -> None:
        """`digest`: the base run's work directory with every section's text as the editor has
        it now (as an export writes it) and the authors' current digests, whose definitions the
        new drafts keep."""
        work_dir = Path(run.work_dir)
        out_dir = work_dir / book_command.OUT_DIRNAME
        if not (out_dir / "structure_graph.json").is_file():
            raise RuntimeError("work directory is missing its base run's outputs; start a full run")
        if not await self._outline_unchanged_since_import(project, work_dir):
            raise RuntimeError("the outline changed since the last run; start a full run")
        flat = assign_positions(await self._outline.list(run.project_id))
        await run_in_threadpool(_write_section_texts, out_dir, flat)
        await self._write_digests(run, project, flat)

    async def _import_digests(self, run: Run, project: Project, *, requested: bool = False) -> None:
        """The digests the run drafted into the project (issue #449). Best-effort: a failure is
        logged and said in a warning event; the run's other results stand. Afterwards the work
        directory's `digests.json` is the project's again (what a later export of it prints)."""
        if self._digests is None:
            return
        out_dir = Path(run.work_dir) / book_command.OUT_DIRNAME
        try:
            bases = None
            if requested:
                bases = {key: run.options.digest_bases.get(key, "") for key in run.options.digest_keys}
            result = await import_digests(
                run.project_id, out_dir, self._outline, self._digests, run_id=run.id, author_id=run.started_by,
                requested=bases, replace_edited=requested and run.target_node_id is not None,
            )
        except Exception:  # noqa: BLE001 - the digests are best-effort
            logger.exception("run %s: importing the chapter digests failed", run.id)
            await self._digests.rollback()
            await self._emit_setup_warning(run, "The chapter summaries this run wrote could not be saved.")
            return
        warnings = [
            (result.kept_edited, "edited by people were kept as they are; the run's draft of them is not saved"),
            (result.changed_meanwhile, "changed while they were being drafted and were kept as they are"),
            (result.stale_text, "were drafted from a text that has changed since and were not saved"),
            (result.replaced_edited, "edited by people were replaced by the new draft, as asked (the edited text is in their history)"),
        ]
        if not requested:
            try:
                old = await stale_protected(self._digests, self._outline, run.project_id)
            except Exception:  # noqa: BLE001 - only a warning
                old = []
            warnings.append((old, "edited by people describe a text that has changed since; the book prints them as they are"))
        for keys, what in warnings:
            if keys:
                await self._emit_setup_warning(run, f"{len(keys)} chapter summary(ies) {what}.")
        try:
            await self._write_digests(run, project)
        except Exception:  # noqa: BLE001 - an export writes them again before it prints them
            logger.exception("run %s: rewriting digests.json failed", run.id)

    async def _write_alts(self, run: Run, project: Project) -> None:
        """The figures' current text alternatives into the run's `out/figure_alts.json` (issue #459)."""
        if self._figures is None:
            return
        figures = await self._figures.list_with_alt(run.project_id)
        out_dir = Path(run.work_dir) / book_command.OUT_DIRNAME
        await run_in_threadpool(lambda: write_alts_file(out_dir, figures))

    async def _prepare_alt_texts(self, run: Run, project: Project) -> None:
        """`alt_text`: the base run's work directory with every section's current text (the captions
        and paragraphs the drafts are written from) and the figures' current text alternatives."""
        work_dir = Path(run.work_dir)
        out_dir = work_dir / book_command.OUT_DIRNAME
        if not (out_dir / "structure_graph.json").is_file():
            raise RuntimeError("work directory is missing its base run's outputs; start a full run")
        if not await self._outline_unchanged_since_import(project, work_dir):
            raise RuntimeError("the outline changed since the last run; start a full run")
        flat = assign_positions(await self._outline.list(run.project_id))
        await run_in_threadpool(_write_section_texts, out_dir, flat)
        await self._write_alts(run, project)
        # The pictures: a figure placed from a source attached since the base run is drafted too.
        await self._download_sources(run, keep_files=True)

    async def _import_alt_texts(self, run: Run, project: Project) -> None:
        """The drafts the run wrote into the figures; a confirmed one only when it was asked for
        by itself. Best-effort, as the digests are."""
        if self._figures is None:
            return
        out_dir = Path(run.work_dir) / book_command.OUT_DIRNAME
        asked = list(run.options.figure_keys) if run.options.alt_texts_asked else []
        try:
            result = await import_alts(
                run.project_id, out_dir, self._figures, asked=asked, bases=run.options.alt_bases
            )
        except Exception:  # noqa: BLE001 - the drafts are best-effort
            logger.exception("run %s: importing the text alternatives failed", run.id)
            await self._emit_setup_warning(run, "The text alternatives this run drafted could not be saved.")
            return
        if result.kept_confirmed:
            await self._emit_setup_warning(
                run, f"{len(result.kept_confirmed)} text alternative(s) a person confirmed or changed were kept as they are."
            )
        try:
            await self._write_alts(run, project)
        except Exception:  # noqa: BLE001 - an export writes them again before it prints them
            logger.exception("run %s: rewriting figure_alts.json failed", run.id)

    async def _import_citation_check(self, run: Run, project: Project) -> None:
        out_dir = Path(run.work_dir) / book_command.OUT_DIRNAME
        try:
            checked = json.loads(
                await run_in_threadpool(
                    (out_dir / book_command.CHECKED_TEXTS_FILENAME).read_text, "utf-8"
                )
            )
            _done, skipped, failed = await graph_import.import_citation_check(
                project,
                Path(run.work_dir),
                {str(k): str(v) for k, v in checked.items()},
                self._outline,
                comment_repository=self._comments,
                run_id=run.id,
            )
        except Exception:  # noqa: BLE001 - the check's results are best-effort
            logger.exception("run %s: importing the citation check failed", run.id)
            return
        if skipped:
            await self._emit_setup_warning(
                run,
                f"{len(skipped)} section(s) changed while they were being checked: their "
                "citations are not marked as checked. Check them again.",
            )
        if failed:
            await self._emit_setup_warning(
                run,
                f"The results of {len(failed)} section(s) could not be saved. Check them again.",
            )

    @staticmethod
    def _load_graph_and_input_sha256_sync(
        graph_path: Path, input_path: Path
    ) -> tuple[dict[str, Any], str]:
        graph_data = json.loads(graph_path.read_text(encoding="utf-8"))
        digest = hashlib.sha256()
        with input_path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        return graph_data, digest.hexdigest()

    @staticmethod
    def _backup_before_regenerate_sync(
        out_dir: Path, graph_path: Path, cli_key: str, run_id: str
    ) -> None:
        """Back up the graph and the target section once per run: the
        backups are tagged with the run id (`regen_history/owner`), so a run
        re-claimed after its worker died (issue #179) keeps the backups of
        its first attempt - the work dir as it was before this run touched
        it - instead of backing up its own half-finished changes."""
        history_dir = out_dir / "regen_history"
        owner = history_dir / _REGEN_OWNER_FILENAME
        section_path = out_dir / "sections" / f"{cli_key}.md"
        if _read_text_or_none(owner) != run_id:
            history_dir.mkdir(parents=True, exist_ok=True)
            # The graph is always backed up (there's always a `structure_graph.
            # json` by the time this runs - `_prepare_regenerate` already
            # checked `graph_path.is_file()`), even though it isn't rewritten
            # until later in the same call, so the backup is guaranteed to be
            # the pre-mutation state.
            shutil.copyfile(graph_path, history_dir / "structure_graph.json.prev")
            section_backup = history_dir / f"{cli_key}.md.prev"
            if section_path.is_file():
                shutil.copyfile(section_path, section_backup)
            elif section_backup.is_file():
                section_backup.unlink()  # another run's: the section did not exist before this one
            owner.write_text(run_id, encoding="utf-8")
        if section_path.is_file():
            section_path.unlink()

    async def _rollback_regenerate(self, run: Run) -> None:
        # Set by this claim's `_prepare_regenerate`; a run ended before that (cancelled or out of
        # attempts at claim time) may still hold backups from an earlier claim: looked up then.
        await roll_back_regenerate(run, self._outline, self._regenerate_cli_key)

    @staticmethod
    def _write_json_sync(path: Path, data: dict[str, Any]) -> None:
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    async def _download_sources(self, run: Run, *, keep_files: bool = False) -> None:
        """Stage every live source under `kb/<source id>/`: its file, its bibliographic-record
        sidecar and its figures' sidecar. `keep_files`: for a run that reuses its base run's
        work directory (a regenerate, an export, a text-alternative draft; issue #466) - a file
        already staged is kept, so only a source attached since is downloaded, and every
        source's sidecars are written again (its record, exclusions and captions as they are
        now). The engine adds such a source to what it keeps of the base run's knowledge base
        (`BookPipeline.absorb_late_sources`); a regenerate builds the knowledge base again."""
        sources = await self._sources.list_all(run.project_id)
        if not sources:
            return
        kb_dir = Path(run.work_dir) / book_command.KB_DIRNAME
        figures_by_source = (
            await self._figures.list_for_sources([source.id for source in sources])
            if self._figures is not None
            else {}
        )
        for source in sources:
            file = await self._files.get(source.file_id)
            if file is None:
                continue
            dest = kb_dir / book_command.staged_source_path(source.id, file.filename)
            dest_dir = dest.parent
            if not (keep_files and await run_in_threadpool(_staged_whole, dest, file.size_bytes)):
                await self._write_source_sync(dest_dir, dest, file.storage_key)
            await run_in_threadpool(_stage_bib_record, dest_dir, source)
            if self._figures is not None:
                await stage_figures(
                    dest_dir,
                    figures_by_source.get(source.id, []),
                    own_work=source.own_work,
                    storage=self._storage,
                )

    async def _write_source_sync(self, dest_dir: Path, dest: Path, storage_key: str) -> None:
        # Streamed straight to disk chunk-by-chunk rather than buffered
        # fully in memory first (issue #55) - a KB source can be a
        # multi-hundred-MB PDF, and holding the whole thing in a Python
        # list before ever writing a byte doubles peak memory for no
        # reason.
        # Written beside it and renamed when complete (issue #466): a download cut off never
        # leaves a partial file that a run reusing the work directory would keep.
        await run_in_threadpool(dest_dir.mkdir, parents=True, exist_ok=True)
        partial = dest.with_name(f"{dest.name}.part")
        handle = await run_in_threadpool(partial.open, "wb")
        try:
            async for chunk in await self._storage.open(storage_key):
                await run_in_threadpool(handle.write, chunk)
                # Flushed per chunk (not just left buffered until `close()`)
                # so a chunk actually lands on disk as it arrives rather
                # than sitting in Python's userspace file buffer - keeping
                # this a real streaming write, not just a write that
                # happens to be split into smaller in-memory pieces.
                await run_in_threadpool(handle.flush)
        except BaseException:
            await run_in_threadpool(handle.close)
            await run_in_threadpool(partial.unlink, missing_ok=True)
            raise
        await run_in_threadpool(handle.close)
        await run_in_threadpool(partial.replace, dest)

    async def _run_subprocess_and_drain(
        self,
        run: Run,
        argv: list[str],
        env: dict[str, str],
        cwd: str,
        *,
        shutdown_event: asyncio.Event | None = None,
    ) -> tuple[int, bool]:
        event_queue: "queue.Queue[RunEvent]" = queue.Queue()
        cancel_event = threading.Event()
        subprocess_done = threading.Event()
        timed_out_event = threading.Event()

        # A run re-claimed after `requeue_stale` (worker crash, or the
        # previous attempt's session was poisoned before it could persist
        # a terminal status) resumes with events already committed for
        # this run.id - restart numbering from there, not 0, or the first
        # `append_batch` of this attempt violates `uq_run_events_run_id_seq`.
        start_seq = await self._events.max_seq(run.id)

        def on_event(event: RunEvent) -> None:
            event_queue.put(event)

        def should_cancel() -> bool:
            return cancel_event.is_set() or (shutdown_event is not None and shutdown_event.is_set())

        async def run_subprocess() -> int:
            try:
                return await run_in_threadpool(
                    subprocess_runner.run,
                    argv,
                    env,
                    cwd,
                    run.work_dir,
                    on_event,
                    should_cancel,
                    cancel_grace_s=self._settings.cli_cancel_grace_s,
                    timeout_s=self._settings.cli_run_timeout_s,
                    start_seq=start_seq,
                    timed_out=timed_out_event,
                )
            finally:
                subprocess_done.set()

        async def drain_loop() -> None:
            # issue #48: a transient DB error here (Postgres restart,
            # connection reset, the run row cascade-deleted, a duplicate
            # `seq`) used to propagate immediately out of `asyncio.gather`,
            # leaving `run_subprocess()` running - and the CLI still
            # spending LLM tokens - with nothing left to ever flip
            # `cancel_event`. Retry a bounded number of times with backoff
            # first; only once that budget is exhausted do we set
            # `cancel_event` (so the concurrently-running `run_subprocess`
            # tears the child down via `subprocess_runner.run`'s own
            # SIGTERM -> SIGKILL handling) and re-raise, so `execute`'s
            # caller sees the child already terminated by the time it
            # catches this and calls `_fail`.
            consecutive_failures = 0
            while True:
                batch: list[RunEvent] = []
                try:
                    while len(batch) < _EVENT_BATCH_SIZE:
                        batch.append(event_queue.get_nowait())
                except queue.Empty:
                    pass
                try:
                    if batch:
                        await self._events.append_batch(run.id, batch)
                    current = await self._runs.get(run.id)
                    if current is not None and current.cancel_requested:
                        cancel_event.set()
                    if self._lease_lost.is_set():
                        # `requeue_stale` handed this run to another worker
                        # (`_keep_lease`): tear our own subprocess down
                        # instead of racing that worker to the finish line
                        # (issue #52).
                        cancel_event.set()
                    # Issue #129: as soon as a `"section"` event is
                    # persisted, upload that leaf's `sections/<key>.md`
                    # (and its review JSON, if any) right away instead of
                    # waiting for the run to reach a terminal state -
                    # `GET /runs/{id}/artifacts` then already shows it
                    # while the CLI is still drafting the next section.
                    # Best-effort and non-fatal by construction (`_upload_
                    # section_artifact` never raises), so a failure here
                    # never counts against this loop's own retry budget
                    # below or aborts the run. Run this *after* the cancel
                    # check/heartbeat above and skip entirely once
                    # `cancel_event` is set - the terminal `upload_artifacts`
                    # call covers any sections not uploaded incrementally,
                    # and racing uploads against an in-flight cancellation
                    # is what made `test_execute_marks_cancelled_when_cancel_
                    # requested_mid_run` intermittently fail.
                    if batch and not cancel_event.is_set():
                        for event in batch:
                            if event.stage != "section":
                                continue
                            node_key = (event.payload or {}).get("nodeKey")
                            if isinstance(node_key, str) and node_key:
                                await self._upload_section_artifact(run, node_key)
                except Exception:
                    consecutive_failures += 1
                    logger.exception(
                        "run %s: drain loop iteration failed (attempt %s/%s)",
                        run.id,
                        consecutive_failures,
                        _DRAIN_MAX_CONSECUTIVE_FAILURES,
                    )
                    if consecutive_failures > _DRAIN_MAX_CONSECUTIVE_FAILURES:
                        cancel_event.set()
                        raise
                    await asyncio.sleep(self._drain_poll_interval_s * consecutive_failures)
                    continue
                else:
                    consecutive_failures = 0

                if subprocess_done.is_set() and event_queue.empty():
                    break
                await asyncio.sleep(self._drain_poll_interval_s)

        # `return_exceptions=True` (rather than a bare `gather`, which
        # re-raises the first exception immediately and abandons the other
        # awaitable) makes `gather` wait for *both* to actually finish -
        # `drain_loop` sets `cancel_event` before re-raising above, and
        # `run_subprocess` polls it, so by the time this line returns the
        # child has already been torn down, not left orphaned.
        exit_code, drain_result = await asyncio.gather(
            run_subprocess(), drain_loop(), return_exceptions=True
        )
        if isinstance(exit_code, BaseException):
            # `subprocess_runner.run` itself doesn't raise in practice, but
            # guard against it anyway: make sure `drain_loop` (which may
            # still be waiting on `subprocess_done`) isn't left hanging, and
            # surface whichever exception actually explains the failure.
            subprocess_done.set()
            if isinstance(drain_result, BaseException) and drain_result is not exit_code:
                logger.error(
                    "run %s: drain loop also failed after run_subprocess raised",
                    run.id,
                    exc_info=drain_result,
                )
            raise exit_code
        if isinstance(drain_result, BaseException):
            raise drain_result
        return exit_code, timed_out_event.is_set()

    async def _finalize(
        self, run: Run, exit_code: int, project: Project, *, timed_out: bool = False, own_key: bool = False
    ) -> Run:
        run_meta = await run_in_threadpool(_read_run_meta, run.work_dir)
        if not _run_meta_belongs_to_this_attempt(run_meta, run.started_at):
            # A cancelled/timed-out regenerate_section/export run shares its
            # base run's work_dir, and its own CLI subprocess never got to
            # rewrite run_meta.json (issue #81) - what's on disk is the base
            # run's (or an earlier attempt's) leftover output. Don't
            # attribute its totals/error to this run.
            run_meta = None
        total_tokens, total_cost = _extract_totals(run_meta)

        current = await self._runs.get(run.id)
        cancel_requested = current.cancel_requested if current is not None else run.cancel_requested

        error_detail: str | None = None
        if cancel_requested and exit_code != 0:
            status = RunStatus.cancelled
            error = "run was cancelled"
        elif exit_code == 0:
            status = RunStatus.succeeded
            error = None
        else:
            status = RunStatus.failed
            if timed_out:
                # Distinguish an API-enforced timeout from an ordinary CLI
                # crash (issue #80) - both exit with a SIGKILL-derived
                # negative code, but only one of them means "this may still
                # have produced usable, resumable output" rather than a
                # real failure.
                error = f"killed by API after {self._settings.cli_run_timeout_s:g}s timeout"
            else:
                # An LLM endpoint failure (a blocked/unknown model, bad key,
                # rate limit, ...) is rewritten into "Generation with model X
                # failed: ..." naming the model this run actually used; the
                # CLI's original text moves to `error_detail`. Anything else
                # keeps the CLI's own wording.
                llm_model = (
                    run.options.llm_model or project.llm_model or default_llm_model(self._settings)
                )
                failure = describe_cli_failure(
                    (run_meta or {}).get("error"),
                    exit_code=exit_code,
                    llm_model=llm_model,
                    run_dialog=run.kind == RunKind.full,
                    own_key=own_key,
                )
                error, error_detail = failure.message, failure.detail
                if failure.detail is not None:
                    # The endpoint's reason, scrubbed, in the worker's log (issue #431).
                    logger.warning(
                        "run %s (%s, model %s): LLM endpoint failure: %s",
                        run.id, run.kind.value, llm_model, scrub_provider_text(failure.detail),
                    )

        run.status = status
        run.exit_code = exit_code
        run.error = error
        run.error_detail = error_detail
        run.cancel_requested = cancel_requested
        run.finished_at = datetime.now(timezone.utc)
        run.total_tokens = total_tokens
        run.total_cost_usd = total_cost

        # Artifacts are uploaded regardless of outcome (whatever the CLI
        # produced before failing is still worth downloading); the outline
        # is only synced back from a run the CLI actually completed.
        await self._upload_artifacts(run, project)
        if status == RunStatus.succeeded:
            if run.kind == RunKind.full:
                # The drafts are matched to chapters by the run's keys: only onto the outline its graph became.
                if await self._import_graph(run, project) and run.options.digests:
                    await self._import_digests(run, project)
            elif run.kind == RunKind.regenerate_section:
                await self._import_target_node(run, project)
                if run.options.digests:
                    await self._import_digests(run, project)
            elif run.kind == RunKind.citation_check:
                await self._import_citation_check(run, project)
            elif run.kind == RunKind.digest:
                await self._import_digests(run, project, requested=True)
            elif run.kind == RunKind.alt_text:
                await self._import_alt_texts(run, project)
            # export: no section was regenerated, nothing to sync back.
        elif run.kind == RunKind.regenerate_section:
            await self._rollback_regenerate(run)
            await self._revert_node_status(run)
        elif run.kind == RunKind.alt_text:
            # The drafts the engine saved before it stopped were never imported: none of them prints.
            try:
                await self._write_alts(run, project)
            except Exception:  # noqa: BLE001 - the next export writes them again
                logger.exception("run %s: rewriting figure_alts.json failed", run.id)

        return await self._persist_terminal_outcome(run)

    async def _fail(self, run: Run, message: str, project: Project | None = None) -> Run:
        return await self._end(run, RunStatus.failed, message, project)

    async def _end(
        self, run: Run, status: RunStatus, message: str, project: Project | None = None
    ) -> Run:
        """End a run without a CLI outcome to read (`_finalize` reads one)."""
        run.status = status
        run.error = message
        run.finished_at = datetime.now(timezone.utc)
        if self._cli_started:
            await self._upload_artifacts(run, project)
        if run.kind == RunKind.regenerate_section:
            await self._rollback_regenerate(run)
            await self._revert_node_status(run)
        return await self._persist_terminal_outcome(run)

    async def _persist_terminal_outcome(self, run: Run) -> Run:
        """Write `run`'s terminal fields via the compare-and-set `finalize`
        (guarded on `status='running'`, and on `locked_by` too when this
        service was constructed with a `worker_id`) rather than
        `RunRepository.update`'s blind full-row overwrite - closes the
        lost-update races from issues #52 (a second worker reclaimed this
        run after `requeue_stale`) and #56 (`RunService.cancel` committed a
        `running` -> `cancelled` transition in between). A `None` result
        means we lost that race: whoever's write *did* land already owns
        emitting the "done" event, so this just returns the row's current,
        authoritative state instead."""
        saved = await self._runs.finalize(run, expected_locked_by=self._worker_id)
        if saved is None:
            logger.warning(
                "run %s: finalize lost the compare-and-set (status/lease changed "
                "concurrently); not overwriting the winning write",
                run.id,
            )
            current = await self._runs.get(run.id)
            return current if current is not None else run
        await self._emit_done(saved)
        if self._notifier is not None:
            await self._notifier.run_finished(saved)
        return saved

    async def _release_for_shutdown(self, run: Run) -> Run:
        """The worker container received SIGTERM: `_run_subprocess_and_
        drain`'s `should_cancel` already SIGTERM'd (then, if needed,
        SIGKILL'd) the CLI child, so the run is no longer making progress
        under this worker. Hand it back to `queued` right away instead of
        leaving it `running` for up to `WORKER_STALE_S` until
        `requeue_stale` notices (issue #52) - a `full` run whose
        `structure_graph.json` already exists gets `options.resume`
        flipped on first, the same way a stale-requeued one does, so
        whichever worker picks it up next resumes instead of starting
        over. A run cancelled meanwhile is not handed back: it ends
        cancelled here (rolled back like any other end), instead of waiting
        in the queue, still shown `queued`, for a claim to end it (#324)."""
        current = await self._runs.get(run.id)
        if (
            current is not None
            and current.cancel_requested
            and current.status == RunStatus.running
            and current.locked_by == self._worker_id  # not a run the stale sweep gave another worker
        ):
            run.cancel_requested = True
            return await self._end(run, RunStatus.cancelled, "run was cancelled", await self._projects.get(run.project_id))
        resume = run.options.resume
        if run.kind == RunKind.full and not resume:
            graph_path = Path(run.work_dir) / book_command.OUT_DIRNAME / "structure_graph.json"
            resume = await run_in_threadpool(graph_path.is_file)

        options = (
            dataclass_asdict(dataclass_replace(run.options, resume=True)) if resume else None
        )
        released = await self._queue.release(
            run.id,
            self._worker_id,
            options=options,
            note=("warning", "worker", "The worker is stopping; the run goes back to the queue and continues"),
        )
        if released:
            logger.info("run %s: worker stopping; handed back to the queue", run.id)
        else:
            logger.warning(
                "run %s: could not release for shutdown (lease already lost); "
                "leaving it to requeue_stale",
                run.id,
            )
        current = await self._runs.get(run.id)
        return current if current is not None else run

    async def _upload_section_artifact(self, run: Run, node_key: str) -> None:
        """Incrementally upload one leaf's `sections/<node_key>.md` (and its
        review JSON, if the CLI has written one yet) the moment its
        `"section"` run event lands (issue #129) - called from `_run_
        subprocess_and_drain`'s drain loop, on the same session/event loop
        as everything else it does there, so no extra concurrency handling
        is needed beyond what that loop already has. Best-effort: never
        raises, matching `_upload_artifacts` below - a failed incremental
        upload is filled in later by the terminal `upload_artifacts` call in
        `_finalize`/`_fail` instead of aborting the run."""
        out_dir = Path(run.work_dir) / book_command.OUT_DIRNAME
        try:
            await artifacts.upload_section_artifacts(
                out_dir, run.id, node_key, self._files, self._artifacts, self._storage
            )
        except Exception:  # noqa: BLE001 - incremental artifact upload is best-effort
            logger.exception(
                "run %s: failed to incrementally upload section %s", run.id, node_key
            )

    async def _upload_artifacts(self, run: Run, project: Project | None) -> None:
        out_dir = Path(run.work_dir) / book_command.OUT_DIRNAME
        if not out_dir.is_dir() or run.kind in LIGHT_RUN_KINDS:
            # A citation check (issue #386) writes back evidence and cards, nothing to download:
            # the work directory's book files are the base run's, not the text it checked.
            return
        rewrite = project is not None and self._settings.rewrite_author_line
        try:
            await artifacts.upload_artifacts(
                out_dir,
                run.id,
                self._files,
                self._artifacts,
                self._storage,
                authors=project.authors if rewrite else None,
            )
        except Exception:  # noqa: BLE001 - artifact upload is best-effort
            logger.exception("run %s: failed to upload artifacts", run.id)

    async def _import_graph(self, run: Run, project: Project) -> bool:
        """The run's graph into the outline; False when it could not be imported (logged)."""
        try:
            await graph_import.import_graph(
                project,
                Path(run.work_dir),
                self._outline,
                self._sources,
                outline_mode=run.options.outline,
                comment_repository=self._comments,
                run_id=run.id,
                author_id=run.started_by,
            )
            project.last_run_id = run.id
            project.updated_at = datetime.now(timezone.utc)
            await self._projects.update(project, fields=("last_run_id",))
        except Exception:  # noqa: BLE001 - graph sync-back is best-effort
            logger.exception("run %s: failed to import structure_graph.json", run.id)
            return False
        await self._record_import(run, project)
        if run.options.outline != "project":
            return True
        # Issue #237: what regenerate compares the outline against from now on (without it,
        # the spec the engine was given - so a regenerate after subdivision gets a 409).
        try:
            imported = _spec_sha256(project, build_tree(await self._outline.list(project.id)))
            await run_in_threadpool(
                (Path(run.work_dir) / book_command.IMPORTED_SPEC_FILENAME).write_text,
                imported + "\n",
                "utf-8",
            )
        except Exception:  # noqa: BLE001 - regenerate then falls back to the input hash
            logger.exception("run %s: failed to record the imported outline", run.id)
        return True

    async def _record_import(self, run: Run, project: Project) -> None:
        """What later runs on this work directory compare the outline against (issue #236):
        the outline's structural version as this import left it."""
        try:
            current = await self._projects.get(project.id)
            if current is None:
                return
            await run_in_threadpool(
                (Path(run.work_dir) / book_command.IMPORTED_OUTLINE_VERSION_FILENAME).write_text,
                f"{current.outline_version}\n",
                "utf-8",
            )
        except Exception:  # noqa: BLE001 - exports then use the base run's files as they are
            logger.exception("run %s: failed to record the imported outline", run.id)

    async def _import_target_node(self, run: Run, project: Project) -> None:
        if run.target_node_id is None:
            return
        try:
            changed = await graph_import.import_single_node(
                project,
                Path(run.work_dir),
                run.target_node_id,
                self._outline,
                comment_repository=self._comments,
                run_id=run.id,
                author_id=run.started_by,
            )
            if not changed:
                # A "succeeded" run that produced no content change (e.g.
                # the target had no section file to regenerate) left the
                # node stuck at `drafting` forever, wasting a full CLI
                # invocation and the tokens it spent for nothing (issue
                # #77). Restore its pre-run status instead of chaining
                # `project.lastRunId` onto a run that changed nothing.
                await self._revert_node_status(run)
                return
            # A succeeded `regenerate_section` run is itself a valid base for
            # the next regenerate/export (same work dir, one more section
            # generated) - chain it the same way a `full` run does.
            project.last_run_id = run.id
            project.updated_at = datetime.now(timezone.utc)
            await self._projects.update(project, fields=("last_run_id",))
        except Exception:  # noqa: BLE001 - graph sync-back is best-effort
            logger.exception("run %s: failed to import structure_graph.json", run.id)

    async def _revert_node_status(self, run: Run) -> None:
        if run.target_node_id is None or run.target_node_previous_status is None:
            return
        try:
            node = await self._outline.get(run.target_node_id)
            if node is None:
                return
            await self._outline.update(
                dataclass_replace(
                    node,
                    status=run.target_node_previous_status,
                    updated_at=datetime.now(timezone.utc),
                ),
                fields=("status",),
            )
        except Exception:  # noqa: BLE001 - status revert is best-effort
            logger.exception("run %s: failed to revert target node status", run.id)

    async def _emit_done(self, run: Run) -> None:
        next_seq = await self._events.max_seq(run.id) + 1
        await self._events.append_batch(run.id, [build_done_event(run, next_seq)])
