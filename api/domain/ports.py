from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Iterable, Mapping, Sequence
from typing import Any, BinaryIO, Literal, Protocol

from datetime import datetime

from api.domain.models import (
    BibStatus,
    AccessRequest,
    AccessRequestStatus,
    AccountSummary,
    AccountToken,
    AccountTokenKind,
    ArtifactKind,
    File,
    FileKind,
    CommentKind,
    LastRun,
    LibraryEntry,
    CommentStatus,
    LlmModelInfo,
    NewNotification,
    NodeCitationText,
    NodeComment,
    Notification,
    NodeCounts,
    ReviewRound,
    SectionVersion,
    OutlineNode,
    Project,
    ProjectMember,
    ProjectOwnership,
    ProjectRole,
    Run,
    RunArtifact,
    RunEvent,
    RunKind,
    RunStatus,
    Source,
    SourceFigure,
    SourceJob,
    User,
)


class ProjectRepository(Protocol):
    async def get(self, project_id: uuid.UUID) -> Project | None: ...

    async def list_with_counts(
        self, limit: int, offset: int, *, viewer: uuid.UUID, everything: bool = False
    ) -> tuple[list[tuple[Project, int, int, LastRun | None, ProjectRole | None]], int]: ...

    async def add(self, project: Project) -> Project: ...

    async def latest_language(self, owner_id: uuid.UUID) -> str | None: ...

    async def update(
        self, project: Project, *, fields: Sequence[str] | None = None
    ) -> Project: ...

    async def delete(self, project_id: uuid.UUID) -> None: ...


class UserRepository(Protocol):
    async def get_by_email(self, email: str) -> User | None: ...

    async def get_by_id(self, user_id: uuid.UUID) -> User | None: ...

    async def add(self, user: User) -> User: ...

    async def update_password(self, user_id: uuid.UUID, password_hash: str) -> User: ...

    async def set_active(self, user_id: uuid.UUID, is_active: bool) -> User: ...

    async def set_llm_api_key(self, user_id: uuid.UUID, encrypted: str, last4: str) -> User: ...

    async def clear_llm_api_key(self, user_id: uuid.UUID) -> User: ...

    async def list(self) -> list[User]: ...

    async def add_new(self, user: User, *, commit: bool = True) -> User: ...

    async def set_admin(self, user_id: uuid.UUID, is_admin: bool) -> User: ...

    async def summaries(self) -> list[AccountSummary]: ...


class AccountTokenRepository(Protocol):
    """One-time links (issue #348); see `SqlAlchemyAccountTokenRepository`."""

    async def add(
        self,
        *,
        kind: AccountTokenKind,
        token_hash: str,
        email: str,
        expires_at: datetime,
        created_by: uuid.UUID | None,
        user_id: uuid.UUID | None = None,
        project_id: uuid.UUID | None = None,
        role: ProjectRole | None = None,
        commit: bool = True,
    ) -> AccountToken: ...

    async def by_hash(self, token_hash: str) -> AccountToken | None: ...

    async def revoke_pending(
        self,
        *,
        kind: AccountTokenKind,
        user_id: uuid.UUID | None = None,
        project_id: uuid.UUID | None = None,
        email: str | None = None,
        commit: bool = True,
    ) -> int: ...

    async def mark_used(self, token_id: uuid.UUID, *, commit: bool = True) -> bool: ...

    async def pending_invites(self, project_id: uuid.UUID) -> list[AccountToken]: ...

    async def revoke(self, token_id: uuid.UUID, *, project_id: uuid.UUID) -> bool: ...

    async def commit(self) -> None: ...


# What `AccessRequestRepository.add` did: stored, or not because the address has a request
# waiting, the sender has too many waiting, or too many requests are kept.
AddOutcome = Literal["stored", "waiting", "source_full", "full"]


class AccessRequestRepository(Protocol):
    """Requests for an account (issue #355); see `SqlAlchemyAccessRequestRepository`."""

    async def add(
        self,
        *,
        email: str,
        display_name: str,
        note: str | None,
        source: str,
        max_kept: int,
        max_per_source: int,
    ) -> AddOutcome: ...

    async def delete_all(self, statuses: set[AccessRequestStatus]) -> int: ...

    async def list(self) -> list[AccessRequest]: ...

    async def list_new(self) -> list[AccessRequest]: ...

    async def get_for_update(self, request_id: uuid.UUID) -> AccessRequest | None: ...

    async def decide(
        self,
        request_id: uuid.UUID,
        status: AccessRequestStatus,
        *,
        by: uuid.UUID,
        user_id: uuid.UUID | None = None,
        commit: bool = True,
    ) -> AccessRequest: ...

    async def delete(self, request_id: uuid.UUID) -> None: ...


class MemberRepository(Protocol):
    """Project membership (issue #341); see `SqlAlchemyMemberRepository`."""

    async def list(self, project_id: uuid.UUID) -> list[ProjectMember]: ...

    async def get(self, project_id: uuid.UUID, user_id: uuid.UUID) -> ProjectMember | None: ...

    async def add(
        self,
        project_id: uuid.UUID,
        user_id: uuid.UUID,
        role: ProjectRole,
        *,
        added_by: uuid.UUID | None,
        commit: bool = True,
    ) -> None: ...

    async def set_role(self, project_id: uuid.UUID, user_id: uuid.UUID, role: ProjectRole) -> bool: ...

    async def remove(
        self,
        project_id: uuid.UUID,
        user_id: uuid.UUID,
        *,
        removed_by: uuid.UUID | None,
        commit: bool = True,
    ) -> bool: ...

    async def transfer(
        self,
        project_id: uuid.UUID,
        new_owner_id: uuid.UUID,
        *,
        previous_owner_id: uuid.UUID,
        by: uuid.UUID | None,
    ) -> None: ...

    async def ownership(self) -> list[ProjectOwnership]: ...


class NotificationRepository(Protocol):
    """`notifications` rows (issue #383), and the reads that decide who gets one; see
    `SqlAlchemyNotificationRepository`."""

    async def add(
        self, notifications: Sequence[NewNotification], *, coalesce: bool, keep_per_user: int, since: datetime
    ) -> None:
        """Store and commit; `coalesce` folds a comment into its recipient's unread row (newer than
        `since`) of the same kind, section and actor. Then each recipient keeps only its
        `keep_per_user` newest."""
        ...

    async def list_for(
        self, user_id: uuid.UUID, *, unread_only: bool, since: datetime, bodies: bool = True
    ) -> list[Notification]:
        """The user's rows created after `since`, newest first, with their read-time context
        (comment texts only with `bodies`)."""
        ...

    async def mark_read(self, user_id: uuid.UUID, ids: Sequence[uuid.UUID] | None, *, read: bool) -> int:
        """Mark the user's rows `ids` (None: every unread one) read or unread; how many changed."""
        ...

    async def prune(self, before: datetime) -> int:
        """Delete every row created before `before`; how many went."""
        ...

    async def owner_of(self, project_id: uuid.UUID) -> uuid.UUID | None:
        """The live project's owner (None: no such project)."""
        ...

    async def roles(self, project_id: uuid.UUID, user_ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, ProjectRole]:
        """The current role of each of `user_ids` in the live project (absent: none)."""
        ...

    async def thread_people(self, thread_id: uuid.UUID) -> set[uuid.UUID]:
        """Authors of the thread's live root and replies."""
        ...

    async def section_writers(self, node_id: uuid.UUID) -> set[uuid.UUID]:
        """Everyone whose text is in the section's history (a run they started, a save, an
        accepted suggestion, a restore)."""
        ...

    async def rollback(self) -> None: ...


class LibraryRepository(Protocol):
    """Imported reference-library entries no source is yet (issue #375); see
    `SqlAlchemyLibraryRepository`."""

    async def lock_project(self, project_id: uuid.UUID) -> None: ...

    async def list(self, project_id: uuid.UUID) -> list[LibraryEntry]: ...

    async def get(self, project_id: uuid.UUID, entry_id: uuid.UUID) -> LibraryEntry | None: ...

    async def add_many(
        self, project_id: uuid.UUID, records: Sequence[dict[str, Any]], *, created_by: uuid.UUID | None, commit: bool = True
    ) -> None: ...

    async def remove(self, entry_id: uuid.UUID, *, source_id: uuid.UUID | None = None, commit: bool = True) -> bool: ...

    async def link(self, entry_id: uuid.UUID, source_id: uuid.UUID) -> None: ...

    async def commit(self) -> None: ...


class AccessRepository(Protocol):
    """The reads access decisions need (issue #341); see `SqlAlchemyAccessRepository`."""

    async def role(self, user_id: uuid.UUID, project_id: uuid.UUID) -> ProjectRole | None: ...

    async def project_exists(self, project_id: uuid.UUID) -> bool: ...

    async def project_of_run(self, run_id: uuid.UUID) -> uuid.UUID | None: ...

    async def project_of_comment(self, comment_id: uuid.UUID) -> uuid.UUID | None: ...

    async def file_uploader(self, file_id: uuid.UUID) -> tuple[bool, uuid.UUID | None]: ...

    async def file_readable_through_project(self, user_id: uuid.UUID, file_id: uuid.UUID) -> bool: ...


class FileStorage(Protocol):
    async def put(
        self,
        key: str,
        stream: BinaryIO,
        content_type: str,
        size_hint: int | None = None,
    ) -> None: ...

    async def open(self, key: str) -> AsyncIterator[bytes]: ...

    async def delete(self, key: str) -> None: ...

    async def exists(self, key: str) -> bool: ...

    async def healthcheck(self) -> None: ...


class FileRepository(Protocol):
    async def add(self, file: File) -> None: ...

    async def get(self, file_id: uuid.UUID) -> File | None: ...

    async def get_many(self, file_ids: Sequence[uuid.UUID]) -> dict[uuid.UUID, File]: ...

    async def list(
        self, limit: int, offset: int, *, uploaded_by: uuid.UUID, kind: FileKind | None = None
    ) -> tuple[Sequence[File], int]: ...

    async def delete(self, file: File) -> None: ...

    async def is_referenced(self, file_id: uuid.UUID) -> bool: ...


class SourceRepository(Protocol):
    # `commit=False` flushes but leaves the transaction open (the source and
    # its upload-time jobs are committed together).
    async def add(self, source: Source, *, commit: bool = True) -> Source: ...

    async def get(self, project_id: uuid.UUID, source_id: uuid.UUID) -> Source | None: ...

    async def get_by_project_and_file(
        self, project_id: uuid.UUID, file_id: uuid.UUID
    ) -> Source | None: ...

    async def list(
        self, project_id: uuid.UUID, limit: int, offset: int
    ) -> tuple[list[Source], int]: ...

    async def list_all(self, project_id: uuid.UUID) -> list[Source]: ...

    async def count(self, project_id: uuid.UUID) -> int: ...

    async def lock_statuses(self, project_id: uuid.UUID, source_ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, BibStatus]: ...

    async def update(self, source: Source, *, fields: Iterable[str] | None = None, commit: bool = True) -> Source: ...

    # Issue #175: compare-and-set `suggested` -> `manual`.
    async def confirm_bibliography(
        self, project_id: uuid.UUID, source_id: uuid.UUID, resolved_at: datetime
    ) -> bool: ...

    # No hard `delete`: `DELETE /projects/{id}/sources/{sourceId}` is a soft
    # delete (`deleted_at` set via `update`), so a removed row stays around
    # for audit purposes and to keep the file's `is_referenced` check honest
    # about what's still attached. Project deletion still hard-deletes every
    # row (soft-deleted or not) via the ORM cascade on `ProjectRecord`.


class SourceFigureRepository(Protocol):
    """Figures mined from sources (issue #187). Rows are soft-deleted; reads
    other than `list_for_sync` see only active figures of active sources."""

    async def list_for_source(
        self, project_id: uuid.UUID, source_id: uuid.UUID
    ) -> list[SourceFigure]: ...

    async def list_for_sources(
        self, source_ids: Sequence[uuid.UUID]
    ) -> dict[uuid.UUID, list[SourceFigure]]: ...

    async def get(
        self, project_id: uuid.UUID, source_id: uuid.UUID, figure_id: uuid.UUID
    ) -> SourceFigure | None: ...

    async def get_by_key(self, project_id: uuid.UUID, figure_key: str) -> SourceFigure | None: ...

    async def search(
        self, project_id: uuid.UUID, query: str | None, *, limit: int, offset: int
    ) -> tuple[list[SourceFigure], int]: ...

    async def kept_counts(self, source_ids: Sequence[uuid.UUID]) -> dict[uuid.UUID, int]: ...

    async def list_for_sync(self, source_id: uuid.UUID) -> list[SourceFigure]:
        """Every row of the source, soft-deleted ones included (re-mining
        revives a figure that comes back, with the user's edits)."""
        ...

    async def save_many(self, figures: Sequence[SourceFigure]) -> None: ...

    async def update_user_fields(
        self, figure_id: uuid.UUID, changes: dict[str, Any], updated_at: datetime
    ) -> SourceFigure:
        """Write only the user's edits (`caption`, `user_excluded`)."""
        ...


class SourceJobRepository(Protocol):
    """The API side of the source-job queue (issue #175); the worker side
    (claim, heartbeat, complete, fail, release, recover_stale) lives on the
    same implementation, `SqlAlchemySourceJobQueue`."""

    async def enqueue(
        self,
        *,
        project_id: uuid.UUID,
        source_id: uuid.UUID,
        kind: str,
        max_attempts: int,
        payload: dict[str, Any] | None = None,
        commit: bool = True,
        requested_by: uuid.UUID | None = None,
    ) -> tuple[SourceJob, bool]:
        """The job, and whether it was queued now (False: an active one existed,
        which keeps its own requester)."""
        ...

    async def cancel_for_source(self, source_id: uuid.UUID) -> int: ...

    async def latest_for_sources(
        self, source_ids: Sequence[uuid.UUID]
    ) -> dict[uuid.UUID, list[SourceJob]]: ...

    async def commit(self) -> None: ...


class OutlineRepository(Protocol):
    async def list(self, project_id: uuid.UUID) -> list[OutlineNode]: ...

    async def list_citation_texts(self, project_id: uuid.UUID) -> list[NodeCitationText]: ...

    async def get(self, node_id: uuid.UUID) -> OutlineNode | None: ...

    async def add(self, node: OutlineNode) -> OutlineNode: ...

    # `commit=False` flushes but leaves the transaction open; finish it with
    # `commit()` (re-anchoring, review rows and the content write are atomic).
    async def update(
        self,
        node: OutlineNode,
        *,
        fields: Sequence[str] | None = None,
        commit: bool = True,
    ) -> OutlineNode: ...

    async def commit(self) -> None: ...

    async def rollback(self) -> None: ...

    # `get` with a row lock (`FOR UPDATE`) and a fresh read.
    async def get_for_update(self, node_id: uuid.UUID) -> OutlineNode | None: ...

    async def delete_subtree(self, project_id: uuid.UUID, root_id: uuid.UUID) -> None: ...

    # Increments `projects.outline_version` (412 if `expected` is stale);
    # every structural writer calls it first. Does not commit.
    async def bump_version(self, project_id: uuid.UUID, expected: int | None = None) -> int: ...

    async def id_in_use(self, node_id: uuid.UUID) -> bool: ...

    async def get_many_including_deleted(
        self, project_id: uuid.UUID, node_ids: Sequence[uuid.UUID]
    ) -> list[OutlineNode]: ...

    async def replace_all(
        self,
        project_id: uuid.UUID,
        nodes: Sequence[OutlineNode],
        *,
        expected_version: int | None = None,
        kept_fields: Mapping[uuid.UUID, Sequence[str]] | None = None,
    ) -> tuple[list[OutlineNode], int]: ...

    async def reorder(
        self,
        project_id: uuid.UUID,
        parent_id: uuid.UUID | None,
        ordered_ids: Sequence[uuid.UUID],
        *,
        commit: bool = True,
    ) -> None: ...

    async def count(self, project_id: uuid.UUID) -> int: ...

    async def clear_content_locked(self, project_id: uuid.UUID) -> int: ...

    # Section history (issue #364, `api.application.section_history`). Writes flush
    # without committing: they belong to the transaction of the text they record.
    async def latest_version(self, node_id: uuid.UUID) -> SectionVersion | None: ...

    async def add_version(self, version: SectionVersion) -> None: ...

    async def fold_into_version(
        self, version_id: uuid.UUID, content_markdown: str, updated_at: datetime
    ) -> None: ...

    # Live versions of the node, oldest first, with `author_name`.
    async def list_versions(self, node_id: uuid.UUID) -> list[SectionVersion]: ...

    # Every revision round of the node, the replaced reviews' too (soft-deleted rows).
    async def list_all_review_rounds(self, node_id: uuid.UUID) -> list[ReviewRound]: ...

    # Deletes for good (`SECTION_HISTORY_KEEP`); flushes, never commits.
    async def delete_versions(self, version_ids: Sequence[uuid.UUID]) -> None: ...

    # Deletes for good the node's replaced (soft-deleted) review rounds of `run_ids`, and
    # those older than `older_than` whose run is not in `keep_run_ids`; the live review's
    # rounds always stay. Flushes, never commits.
    async def delete_replaced_review_rounds(
        self,
        node_id: uuid.UUID,
        *,
        run_ids: Iterable[uuid.UUID],
        older_than: datetime,
        keep_run_ids: Iterable[uuid.UUID],
    ) -> None: ...

    # The nodes (live or soft-deleted) that have any history.
    async def nodes_with_versions(self) -> list[uuid.UUID]: ...


class CommentRepository(Protocol):
    async def get(
        self, comment_id: uuid.UUID, *, include_deleted: bool = False
    ) -> NodeComment | None: ...

    # Whole threads: the roots matching the filters plus all their live replies.
    async def list_threads_for_node(
        self,
        node_id: uuid.UUID,
        *,
        kind: CommentKind | None = None,
        status: CommentStatus | None = None,
    ) -> list[NodeComment]: ...

    # limit/offset page the matching roots; returns (rows, total matching roots).
    async def list_threads_for_project(
        self,
        project_id: uuid.UUID,
        *,
        kind: CommentKind | None = None,
        status: CommentStatus | None = None,
        limit: int,
        offset: int,
    ) -> tuple[list[NodeComment], int]: ...

    # For a reply, locks and re-checks the live root in the same transaction
    # (NotFound if it was deleted meanwhile) and reopens a resolved root.
    async def add(self, comment: NodeComment, *, commit: bool = True) -> NodeComment: ...

    async def update(
        self, comment: NodeComment, *, fields: Sequence[str], commit: bool = True
    ) -> NodeComment: ...

    async def commit(self) -> None: ...

    async def rollback(self) -> None: ...

    # Rows whose anchor must follow the node's text (see the implementation).
    async def list_anchored_for_node(self, node_id: uuid.UUID) -> list[NodeComment]: ...

    # Bulk `(id, anchor, status | None)` write; no commit unless asked.
    async def update_anchors(
        self,
        updates: Sequence[tuple[uuid.UUID, dict | None, CommentStatus | None]],
        *,
        commit: bool = False,
    ) -> None: ...

    # `review` roots of the node incl. soft-deleted, and live reply counts.
    async def list_reviews_for_node(
        self, node_id: uuid.UUID
    ) -> tuple[list[NodeComment], dict[uuid.UUID, int]]: ...

    async def bulk_update(self, rows: Sequence[dict]) -> None: ...

    async def add_many(self, comments: Sequence[NodeComment]) -> None: ...

    async def supersede(self, comment_ids: Sequence[uuid.UUID]) -> None: ...

    async def set_status_many(
        self, comment_ids: Sequence[uuid.UUID], status: CommentStatus
    ) -> None: ...

    async def get_many(self, comment_ids: Sequence[uuid.UUID]) -> list[NodeComment]: ...

    async def list_threads(self, thread_ids: Sequence[uuid.UUID]) -> list[NodeComment]: ...

    async def list_thread(self, thread_id: uuid.UUID) -> list[NodeComment]: ...

    async def transition_suggestion(
        self,
        comment_id: uuid.UUID,
        expected: CommentStatus,
        *,
        status: CommentStatus,
        payload: dict | None = None,
        body_markdown: str | None = None,
        commit: bool = True,
        include_deleted: bool = False,
    ) -> bool: ...

    async def count_running_suggestions(
        self,
        *,
        node_id: uuid.UUID | None = None,
        author_id: uuid.UUID | None = None,
        proofreads: bool | None = None,
    ) -> int: ...

    async def list_running_suggestion_ids(
        self, project_id: uuid.UUID, author_id: uuid.UUID
    ) -> list[uuid.UUID]: ...

    async def soft_delete_thread(self, thread_id: uuid.UUID) -> None: ...

    async def soft_delete(self, comment_id: uuid.UUID) -> None: ...

    # {node_id: badge counts}, one grouped query.
    async def counts_for_project(self, project_id: uuid.UUID) -> dict[uuid.UUID, NodeCounts]: ...

    # Issue #310: a section's revision rounds - replace them (soft delete) in
    # the caller's transaction; list the live ones in order.
    async def replace_review_rounds(
        self, project_id: uuid.UUID, node_id: uuid.UUID, rounds: Sequence[ReviewRound]
    ) -> None: ...

    async def list_review_rounds(self, node_id: uuid.UUID) -> list[ReviewRound]: ...

    # Open/orphaned `review` roots of the project's live nodes (no replies).
    async def list_open_reviews_for_project(self, project_id: uuid.UUID) -> list[NodeComment]: ...


class RunRepository(Protocol):
    async def get(self, run_id: uuid.UUID) -> Run | None: ...

    async def get_active_for_project(self, project_id: uuid.UUID) -> Run | None: ...

    # Issue #134 review: serializes admission for `project_id` across
    # concurrent requests for the rest of the current transaction (a
    # Postgres `pg_advisory_xact_lock`, released automatically at
    # commit/rollback; a no-op on sqlite, where the test suite never runs
    # concurrently). `RunService.create`/`regenerate_node`/`export`/`retry`
    # each call this *before* `list_active_for_project` so two requests
    # racing the same project's admission decision (e.g. a double-click)
    # serialize instead of both reading an empty/under-cap lane and both
    # being admitted - `uq_runs_project_running` only backstops "one
    # running run", it can't catch a second `queued` row the admission
    # rules should have refused (e.g. a `regenerate` queued alongside a
    # `full` run).
    async def lock_project_for_admission(self, project_id: uuid.UUID) -> None: ...

    # Issue #134: every queued-or-running run for `project_id`, oldest
    # first - the project's whole "lane". Unlike `get_active_for_project`
    # (still used by the outline structural-edit guard and project delete,
    # whose semantics are unchanged), this can return more than one run
    # once a project may hold several `queued` runs at once; it backs both
    # `queue_admission_blocker` (the caller passes its own about-to-create
    # run's `kind` plus this list) and `RunService.queue_position`.
    async def list_active_for_project(self, project_id: uuid.UUID) -> list[Run]: ...

    # Per-user LLM key: how many runs *other than* `exclude_run_id` that `user_id` started are
    # currently `running` (any project) - `GenerationService` splits `LLM_USER_KEY_CONCURRENCY`
    # across them, since the gateway's parallel-request limit is per key, not per run.
    async def count_running_for_user(
        self, user_id: uuid.UUID, *, exclude_run_id: uuid.UUID
    ) -> int: ...

    # Issue #386: whether `user_id` has a `citation_check` queued or running in any project (one
    # at a time per person: each takes one request beside the key's budget).
    async def has_active_check_for_user(self, user_id: uuid.UUID) -> bool: ...

    # ...and whether a `citation_check` on the shared deployment key (its starter has no usable key
    # of their own; with `user_keys` False, any) is queued or running: one at a time deployment-wide.
    async def has_active_shared_key_check(self, *, user_keys: bool) -> bool: ...

    # The shared deployment key's runs: how many runs other than `exclude_run_id` are `running`
    # without a key of their own (with `user_keys` False, every running run).
    async def count_running_on_shared_key(
        self, *, exclude_run_id: uuid.UUID, user_keys: bool
    ) -> int: ...

    async def list(
        self,
        project_id: uuid.UUID,
        limit: int,
        offset: int,
        *,
        statuses: Sequence[RunStatus] | None = None,
        kinds: Sequence[RunKind] | None = None,
    ) -> tuple[list[Run], int]: ...

    # 1-based position of `run` among its project's other `queued` runs,
    # ordered by `queued_at` - `None` for a run that isn't `queued` (a
    # `running` run has no "position", it's already executing; a terminal
    # run never had one to report).
    async def queue_position(self, run: Run) -> int | None: ...

    async def add(self, run: Run, *, events: Sequence[RunEvent] = ()) -> Run:
        """Insert `run` (queued) and, in the same transaction, its first `events`."""
        ...

    async def update(self, run: Run) -> Run: ...

    async def finalize(
        self, run: Run, *, expected_locked_by: str | None = None
    ) -> Run | None: ...

    async def request_cancel(self, run_id: uuid.UUID) -> tuple[Run | None, bool]: ...

    async def hold_for_cancel(self, run_id: uuid.UUID, holder: str) -> bool: ...

    async def flag_cancel(self, run_id: uuid.UUID) -> Run | None: ...

    async def list_stale_work_dirs(self, cutoff: datetime) -> list[str]: ...

    async def list_all_work_dirs(self) -> list[str]: ...

    async def list_by_work_dir(self, work_dir: str) -> list[Run]: ...

    async def rollback(self) -> None: ...


class RunEventRepository(Protocol):
    async def append_batch(self, run_id: uuid.UUID, events: Sequence[RunEvent]) -> None: ...

    async def list(
        self, run_id: uuid.UUID, after_seq: int, limit: int
    ) -> tuple[list[RunEvent], int]: ...

    async def list_after(
        self, run_id: uuid.UUID, after_seq: int, limit: int
    ) -> list[RunEvent]: ...

    async def max_seq(self, run_id: uuid.UUID) -> int: ...


class RunArtifactRepository(Protocol):
    async def add(self, artifact: RunArtifact) -> RunArtifact: ...

    async def list(
        self, run_id: uuid.UUID, limit: int, offset: int, kind: ArtifactKind | None = None
    ) -> tuple[list[RunArtifact], int]:
        """`kind` (issue #129 review, fix 6) restricts the page to just that
        `ArtifactKind` - `GET /runs/{id}/artifacts?kind=...` uses this so a
        big book's `section_reviews/*` rows don't crowd `sections/*.md` out
        of the default 200-row page (the repository orders by
        `relative_path`, and `section_reviews` sorts before `sections`)."""
        ...

    async def count_by_kind(self, run_id: uuid.UUID) -> dict[ArtifactKind, int]:
        """Every `ArtifactKind` this run has at least one artifact for, with
        its count - backs `GET /runs/{id}/artifacts/summary`'s `countsByKind`
        so the frontend's "N of M sections generated" counter and per-kind
        paging don't need to fetch every artifact just to count them."""
        ...

    async def delete_by_run(self, run_id: uuid.UUID) -> None: ...

    async def delete_many(self, artifact_ids: Sequence[uuid.UUID]) -> None:
        """Delete specific `RunArtifact` rows by id - the incremental-upload path
        (issue #129) uses this to replace just the one artifact whose content
        changed, rather than `delete_by_run`'s "delete everything for this
        run" (which would also throw away every other already-uploaded,
        still-unchanged section)."""
        ...

    async def get_many_by_paths(
        self, run_id: uuid.UUID, relative_paths: Sequence[str]
    ) -> list[RunArtifact]:
        """Look up whichever of `relative_paths` already have a `RunArtifact`
        row for `run_id` - the incremental per-section upload path (issue
        #129) uses this instead of `list`'s full-run page (paired with a
        `FileRepository.get_many` over every row) just to check the 1-2 paths
        one finished section touches."""
        ...


class ModelCatalog(Protocol):
    """Issue #128: queries the configured OpenAI-compatible LLM endpoint for the
    models it offers. Behind a port so `SystemService` (and its tests) never talk to a real
    network endpoint directly - `api.infrastructure.llm.model_catalog.UrllibModelCatalog` is the
    only implementation, wrapped in `CachingModelCatalog` for the in-process ~5-minute cache."""

    async def list_models(self) -> list[LlmModelInfo]:
        """Raises on any network/HTTP/parse failure - `SystemService.list_models` is the one
        place that catches it and degrades to an empty list plus a warning instead of a 5xx."""
        ...


class RunQueue(Protocol):
    async def claim(self, worker_id: str) -> Run | None: ...

    async def heartbeat(self, run_id: uuid.UUID, worker_id: str | None = None) -> bool: ...

    async def release(
        self,
        run_id: uuid.UUID,
        worker_id: str | None = None,
        *,
        options: dict[str, Any] | None = None,
        note: tuple[str, str, str] | None = None,
    ) -> bool: ...

    async def requeue_stale(self, older_than_s: float) -> int: ...
