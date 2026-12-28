from __future__ import annotations

import enum
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Literal

from sqlalchemy import Boolean, CHAR, BigInteger, DateTime, Enum as SqlEnum, ForeignKey, Text, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from api.core.db import Base


class TargetAudience(str, enum.Enum):
    UNDERGRADUATE = "undergraduate"
    GRADUATE = "graduate"
    PHD_RESEARCHER = "phd_researcher"
    INDUSTRY_PRACTITIONER = "industry_practitioner"


class OutputFormat(str, enum.Enum):
    MARKDOWN = "markdown"
    LATEX = "latex"
    PDF = "pdf"


@dataclass
class Project:
    id: uuid.UUID
    owner_id: uuid.UUID
    title: str
    subtitle: str
    authors: list[str]
    topic: str
    target_audience: TargetAudience
    total_pages_budget: int
    equation_frequency_level: int
    do_consider_outline: bool
    do_consider_previous_sections: bool
    output_format: OutputFormat
    max_outline_levels: int
    additional_requirements: str | None
    # Issue #128: always a concrete model id, never `None` - `ProjectService.create`
    # initializes it from `AUTOGENBOOK_LLM_MODEL` (or `FALLBACK_LLM_MODEL`) when the caller
    # doesn't supply one, and the migration backfilling this column did the same for every
    # pre-existing row. `RunOptions.llm_model` falls back to this when a run doesn't override it.
    llm_model: str
    last_run_id: uuid.UUID | None
    created_at: datetime
    updated_at: datetime
    # Derived, never persisted on this row: `owner_id`'s matching
    # `users.display_name` at read time, joined in by the repository
    # (`SqlAlchemyProjectRepository`) rather than looked up per-row by a
    # service.
    owner_name: str = ""
    # Issue #185: the outline's structural version (its ETag), read-only here -
    # only `SqlAlchemyOutlineRepository` ever writes it.
    outline_version: int = 0
    # Issue #185: the book's output language (ISO 639-1, one of
    # `engine.spec.language.LANGUAGE_NAMES`); None (projects from before it)
    # leaves the engine to detect it from the spec text.
    language: str | None = None
    # Issue #176: a CSL style id (`engine.assemble.styles`, canonical, never
    # an alias); None = the engine's default for the book's language.
    citation_style: str | None = None
    # Issue #249: "Extended reviews" - a second revision round of a section
    # whenever a major issue is still open after the first (the engine's
    # `--extended-reviews`); off, only critical and major grounding/citation
    # issues earn one.
    extended_reviews: bool = False
    # Issue #384: exports close with a statement of how AI was used (`ai_use.json`, `--ai-use`).
    ai_statement: bool = False
    # Issue #449: a summary and key terms close each chapter and a glossary the book; on by default (#484).
    chapter_digests: bool = True


@dataclass
class LastRun:
    """What a project list shows of a project's last run, read in the list's own query (issue
    #327: the projects hub used to fetch every card's last run on its own)."""

    status: RunStatus
    queued_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    total_cost_usd: float | None


@dataclass
class ProjectSummary:
    id: uuid.UUID
    title: str
    subtitle: str
    authors: list[str]
    topic: str
    target_audience: TargetAudience
    total_pages_budget: int
    sources_count: int
    outline_node_count: int
    last_run_id: uuid.UUID | None
    created_at: datetime
    updated_at: datetime
    owner_id: uuid.UUID
    owner_name: str = ""
    # `last_run_id`'s run; None when there is none (or the row is gone).
    last_run: LastRun | None = None
    # Issue #341: the listing user's role; None only under `PROJECT_ACCESS=observe`
    # for a project they are not in.
    my_role: ProjectRole | None = None


@dataclass
class User:
    id: uuid.UUID
    email: str
    display_name: str
    password_hash: str
    is_active: bool
    password_changed_at: datetime
    created_at: datetime
    updated_at: datetime
    # Per-user LLM key (see `UserRecord`): ciphertext only, never the plain key.
    llm_api_key_encrypted: str | None = None
    llm_api_key_last4: str | None = None
    llm_api_key_updated_at: datetime | None = None
    # Issue #348: may use the accounts screen; granted only by the CLI.
    is_admin: bool = False


class ProjectRole(str, enum.Enum):
    """What a user is in a project (issue #341). Exactly one `owner`, held in
    `projects.owner_id`; the other three are `project_members` rows."""

    owner = "owner"
    editor = "editor"
    reviewer = "reviewer"
    reader = "reader"


# The roles a `project_members` row may hold (its CHECK constraint): never the owner.
MEMBER_ROLES = (ProjectRole.editor, ProjectRole.reviewer, ProjectRole.reader)


@dataclass
class ProjectMember:
    """A user's live membership of a project they do not own, with the account
    fields a member list shows (joined at read time)."""

    project_id: uuid.UUID
    user_id: uuid.UUID
    role: ProjectRole
    email: str
    display_name: str
    is_active: bool
    added_by: uuid.UUID | None
    created_at: datetime
    updated_at: datetime


class AccountTokenKind(str, enum.Enum):
    password = "password"
    invite = "invite"


@dataclass
class AccountToken:
    """A one-time link (issue #348); the token itself is never kept, only its hash."""

    id: uuid.UUID
    kind: AccountTokenKind
    email: str
    user_id: uuid.UUID | None
    project_id: uuid.UUID | None
    role: ProjectRole | None
    created_by: uuid.UUID | None
    created_at: datetime
    expires_at: datetime
    used_at: datetime | None
    revoked_at: datetime | None


class AccessRequestStatus(str, enum.Enum):
    new = "new"
    approved = "approved"
    dismissed = "dismissed"


@dataclass
class AccessRequest:
    """Someone without an account asking for one (issue #355), from the public page. Stored
    and shown as plain text. `user_id` is the account an approval made (or found)."""

    id: uuid.UUID
    email: str
    display_name: str
    note: str | None
    status: AccessRequestStatus
    created_at: datetime
    decided_at: datetime | None = None
    decided_by: uuid.UUID | None = None
    user_id: uuid.UUID | None = None


class NotificationKind(str, enum.Enum):
    """What a notification tells its recipient (issue #383). Every kind but
    `access_request` is a `notifications` row; an access request is the
    `access_requests` row itself, listed for administrators while it is `new`."""

    run_succeeded = "run_succeeded"
    run_failed = "run_failed"
    member_added = "member_added"
    role_changed = "role_changed"
    member_removed = "member_removed"
    comment_reply = "comment_reply"
    section_comment = "section_comment"
    suggestion_pending = "suggestion_pending"
    invite_accepted = "invite_accepted"
    access_request = "access_request"


# The kinds stored in `notifications` (its CHECK constraint).
STORED_NOTIFICATION_KINDS = tuple(k for k in NotificationKind if k != NotificationKind.access_request)


@dataclass
class NewNotification:
    """A notification to write: for `user_id`, about what `actor_id` did (None: the system)."""

    user_id: uuid.UUID
    kind: NotificationKind
    project_id: uuid.UUID | None = None
    actor_id: uuid.UUID | None = None
    node_id: uuid.UUID | None = None
    comment_id: uuid.UUID | None = None
    run_id: uuid.UUID | None = None
    payload: dict[str, Any] = field(default_factory=dict)


@dataclass
class Notification:
    """A stored notification as its recipient's list reads it: the row, and what the read
    joined in at that moment (the recipient's current role in the project, whether the
    section, comment and run still exist). `api.application.notifications.visible` decides
    from these whether the recipient may still see it."""

    id: uuid.UUID
    user_id: uuid.UUID
    kind: NotificationKind
    created_at: datetime
    read_at: datetime | None
    project_id: uuid.UUID | None
    actor_id: uuid.UUID | None
    node_id: uuid.UUID | None
    comment_id: uuid.UUID | None
    run_id: uuid.UUID | None
    payload: dict[str, Any]
    # Joined at read time.
    role: ProjectRole | None = None
    project_title: str | None = None
    node_title: str | None = None
    node_live: bool = False
    comment_live: bool = False
    comment_status: CommentStatus | None = None
    comment_body: str | None = None
    run_live: bool = False
    actor_name: str | None = None


@dataclass
class AccountSummary:
    """An account as the accounts screen lists it: never the LLM key, only whether one is set."""

    id: uuid.UUID
    email: str
    display_name: str
    is_active: bool
    is_admin: bool
    has_llm_key: bool
    owned_projects: int
    created_at: datetime


@dataclass
class ProjectOwnership:
    """A live project and its owner account, as the admin CLI lists them."""

    project_id: uuid.UUID
    title: str
    owner_email: str
    owner_active: bool


class SourceType(str, enum.Enum):
    pdf = "pdf"
    doc = "doc"
    ppt = "ppt"
    md = "md"
    txt = "txt"
    slides = "slides"
    arxiv = "arxiv"
    notes = "notes"
    bibtex = "bibtex"
    latex = "latex"
    url = "url"
    book = "book"
    dataset = "dataset"
    # Issue #187: a picture (png/jpg/webp/gif) the user uploaded as a source;
    # it yields no text chunks, only one figure.
    image = "image"


class SourceStatus(str, enum.Enum):
    ready = "ready"
    indexed = "indexed"
    error = "error"


class BibStatus(str, enum.Enum):
    """How a source's bibliographic record (`Source.bib_record`, CSL-JSON)
    came to be: `verified` from an identifier lookup (DOI, ISBN, arXiv) or a
    title search whose DOI record agrees on title, first author and year,
    `suggested` from another title-search hit or the LLM (awaits
    confirmation; cited by the file name until then),
    `manual` entered or confirmed by a user (never overwritten by a job),
    `missing` none yet."""

    verified = "verified"
    suggested = "suggested"
    manual = "manual"
    missing = "missing"


class SourceJobStatus(str, enum.Enum):
    queued = "queued"
    running = "running"
    succeeded = "succeeded"
    failed = "failed"
    cancelled = "cancelled"


# At most one job per (source, kind) is in one of these (a partial unique
# index backs it), which is what makes enqueueing idempotent.
SOURCE_JOB_ACTIVE_STATUSES = (SourceJobStatus.queued, SourceJobStatus.running)


@dataclass
class SourceJob:
    """One unit of upload-time background work on a source (`source_jobs`),
    run by the worker's source-job loop. `kind` names the handler
    (`api.application.source_jobs`); kinds are plain strings registered in
    code, not a DB enum. `attempts` counts claims; a failed or lost attempt is
    retried (after `available_at`) until `attempts == max_attempts`."""

    id: uuid.UUID
    project_id: uuid.UUID
    source_id: uuid.UUID
    kind: str
    status: SourceJobStatus
    payload: dict[str, Any]
    result: dict[str, Any] | None
    error: str | None
    attempts: int
    max_attempts: int
    locked_by: str | None
    heartbeat_at: datetime | None
    available_at: datetime
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    updated_at: datetime
    # Issue #341: who queued it (an upload, a re-queue); NULL for jobs queued by a
    # migration or before this was recorded.
    requested_by: uuid.UUID | None = None


@dataclass
class Source:
    id: uuid.UUID
    project_id: uuid.UUID
    # Nullable: `SourceService.remove` (soft delete) detaches this so the
    # `RESTRICT` FK on `project_sources.file_id` no longer blocks deleting
    # the file the source used to reference. Every live (non-soft-deleted)
    # row still has a real file behind it - the repository's `get`/`list`/
    # `list_all` all filter `deleted_at IS NULL`, so `None` is only ever
    # observed on a source that's already gone from the API's view.
    file_id: uuid.UUID | None
    source_type: SourceType
    authors: str | None
    year: str | None
    doi: str | None
    url: str | None
    description: str | None
    chunks_count: int | None
    status: SourceStatus
    created_at: datetime
    deleted_at: datetime | None
    # Issue #175: the source's CSL-JSON item (`id` = its KB source id) and
    # where it came from (`bib_source`: doi|isbn|arxiv|crossref-search|
    # openalex-search|llm|bibtex|user|import - a reference library, issue #375).
    bib_record: dict[str, Any] | None = None
    bib_status: BibStatus = BibStatus.missing
    bib_source: str | None = None
    bib_resolved_at: datetime | None = None
    # Issue #187: the user made this source's pictures, so its figures get no
    # credit line in generated text.
    own_work: bool = False
    # Pages (PDF) or slides (PPTX) of the file; None when unknown or not paged.
    locator_count: int | None = None
    # Derived, never persisted on this row: the latest `source_jobs` row per
    # kind, filled in by `SourceService` from one batched query per request.
    jobs: list[SourceJob] = field(default_factory=list)
    # Derived: how many of the source's figures are kept (not excluded).
    figures_count: int = 0

    @property
    def citable_record(self) -> dict[str, Any] | None:
        """The record a run stages as the engine's sidecar and the preview
        reads, with `bib_status`: None while the status is `missing`. A
        `suggested` one is cited by file name until the user confirms it
        (`engine.assemble.records.SourceItems`, issue #241)."""
        return self.bib_record if self.bib_status is not BibStatus.missing else None


# `SourceFigure.exclude_reason` of a figure the user set aside.
USER_EXCLUDED = "user"


@dataclass
class LibraryEntry:
    """An entry of a reference library a person imported that no source of the project is yet
    (issue #375): its CSL-JSON record, listed as "no file yet". It is not citable - citations
    are checked against a source's text - until a file is attached, which makes it a source
    with this record (`source_id`, and the entry is gone from the list)."""

    id: uuid.UUID
    project_id: uuid.UUID
    record: dict[str, Any]
    created_by: uuid.UUID | None
    created_at: datetime
    source_id: uuid.UUID | None = None
    deleted_at: datetime | None = None


@dataclass
class SourceFigure:
    """A picture, chart or diagram mined from a source (issue #187) by the
    `figures` source job (`api.application.figure_job`), which runs
    `python -m engine.figures`. `figure_key` is the engine's figure id
    (`fig_<kb source id>_<locator>_<position>`), the same id a run uses, so it
    is what generated Markdown refers to (`fig:<figure_key>`).

    Miner fields (everything but `caption` and `user_excluded`) are refreshed
    whenever the source is mined again; the user's decisions live in columns
    of their own, which re-mining never writes, so they survive it per
    `figure_key`: `caption` (an override of `caption_original`, None = keep
    the source's own) and `user_excluded` (None = follow the miner's
    `mined_excluded`). `excluded`/`exclude_reason` are the effective verdict:
    the user's when they made one (reason `user` when they set it aside), else
    the miner's (`repeated`, `duplicate`, `blank`, `decorative`, `small`)."""

    id: uuid.UUID
    project_id: uuid.UUID
    source_id: uuid.UUID
    figure_key: str
    locator: str  # page | slide | figure | image
    number: int | None  # page/slide/picture number, None for an image source
    position: int  # 1-based among the figures of the same locator
    label: str
    caption_original: str
    caption: str | None
    context: str
    description: str
    kind: str
    origin: str
    width: int
    height: int
    sha256: str
    phash: str
    confidence: float
    mined_excluded: bool
    mined_exclude_reason: str | None
    user_excluded: bool | None
    bbox: list[float] | None
    storage_key: str
    thumb_storage_key: str
    source_sha256: str
    miner: str  # `engine.figures.mine.MINER_VERSION` that mined it
    created_at: datetime
    updated_at: datetime
    deleted_at: datetime | None = None
    # A table picture rebuilt as a table (`engine.figures.tables`): its rows, header first,
    # and the check that confirmed every cell; empty when the picture is printed instead.
    table_rows: list[list[str]] = field(default_factory=list)
    table_check: str = ""
    # Issue #459: the text alternative in the book and its state (`none` | `drafted` | `confirmed`);
    # `alt_drafted`: the system drafted it; who confirmed or wrote it last, and when.
    alt_text: str | None = None
    alt_state: str = "none"
    alt_drafted: bool = False
    alt_by: uuid.UUID | None = None
    alt_at: datetime | None = None

    @property
    def effective_caption(self) -> str:
        return self.caption if self.caption is not None else self.caption_original

    @property
    def excluded(self) -> bool:
        return self.user_excluded if self.user_excluded is not None else self.mined_excluded

    @property
    def exclude_reason(self) -> str | None:
        if self.user_excluded is not None:
            return USER_EXCLUDED if self.user_excluded else None
        return (self.mined_exclude_reason or None) if self.mined_excluded else None


class NodeStatus(str, enum.Enum):
    NOT_STARTED = "not_started"
    DRAFTING = "drafting"
    REVIEW_READY = "review_ready"
    COMPILED = "compiled"


class MathLevel(str, enum.Enum):
    INTRODUCTORY = "introductory"
    RIGOROUS = "rigorous"
    FORMAL_PROOF = "formal_proof"
    APPLIED = "applied"


class SourceScope(str, enum.Enum):
    """Which project sources an outline node's sections retrieve from."""

    # Issue #138: `inherit` uses the nearest ancestor's scope (all sources at
    # the top level), `all` searches every source, `selected` only
    # `source_ids`.

    INHERIT = "inherit"
    ALL = "all"
    SELECTED = "selected"


@dataclass(frozen=True)
class NodeCitationText:
    """Issue #386 (A3b): only what the review overview's citation counts read of a live node."""

    id: uuid.UUID
    parent_id: uuid.UUID | None
    content_markdown: str
    rag_citations: list[dict]


@dataclass
class OutlineNode:
    id: uuid.UUID
    project_id: uuid.UUID
    parent_id: uuid.UUID | None
    order_index: int
    title: str
    summary: str
    status: NodeStatus
    target_pages: float
    word_budget: int
    actual_words: int
    equation_density_level: int
    math_level: MathLevel
    sub_prompt: str | None
    content_markdown: str
    content_latex: str
    rag_citations: list[dict]
    reviewer_score: float | None
    reviewer_notes: str | None
    created_at: datetime
    updated_at: datetime
    # Soft delete: set (recursively, for the whole subtree) instead of a SQL
    # DELETE by `OutlineRepository.delete_subtree`. NULL = live; repository
    # reads filter it out by default, so a service/schema never needs to
    # check it directly.
    deleted_at: datetime | None = None
    # Server-derived, never persisted as-is on their own (`cli_key` is a real
    # column recomputed on every structural change; `level`/`section_number`
    # are never stored at all) - populated by
    # `api.domain.outline.assign_positions` before a node reaches a schema.
    cli_key: str | None = None
    level: int = 0
    section_number: str = ""
    # Issue #138: per-node knowledge-base scoping. `source_ids` is only ever
    # non-empty when `source_scope` is `selected` (`OutlineService.update`
    # enforces it); it lists live `project_sources.id`s of this project.
    source_scope: SourceScope = SourceScope.INHERIT
    source_ids: list[uuid.UUID] = field(default_factory=list)
    # Issue #113: a content-locked leaf is never re-written by a run - its
    # `content_markdown` ships into the run's work dir verbatim and the CLI
    # keeps it, while still feeding it into the cross-section context. Only
    # settable on a leaf with non-blank content (`OutlineService.update`).
    content_locked: bool = False
    # Issue #182: derived, never persisted on the node - filled in by
    # `OutlineService` from one grouped `node_comments` query per request.
    open_comment_count: int = 0
    pending_suggestion_count: int = 0
    # Issue #310: open (not dismissed) `review` rows of this node by severity,
    # from the same grouped query. Counts of the node's own rows only; a
    # parent's roll-up is the client's (it has the tree).
    open_major_issue_count: int = 0
    open_minor_issue_count: int = 0
    # Issue #182: the latest reviewer verdict for this section, set by the
    # graph import (`api.application.review_import`): `{okToKeep, issueCount,
    # suggestedEdits[], retrievalQueries[], runId, reviewedAt}`; None = never
    # reviewed. Replaced wholesale by every new review of the node.
    review_summary: dict | None = None


class CommentKind(str, enum.Enum):
    COMMENT = "comment"
    SUGGESTION = "suggestion"
    REVIEW = "review"


class CommentStatus(str, enum.Enum):
    """Comment and review rows: `open | resolved | orphaned`. Suggestion rows:
    `running` (job in flight, cancellable), `pending` (finished, awaiting
    accept/reject), `accepted`, `rejected`, `failed`, `cancelled`. A DB CHECK
    (`ck_node_comments_kind_status`) enforces the pairing."""

    OPEN = "open"
    RESOLVED = "resolved"
    ORPHANED = "orphaned"
    RUNNING = "running"
    PENDING = "pending"
    ACCEPTED = "accepted"
    REJECTED = "rejected"
    FAILED = "failed"
    CANCELLED = "cancelled"


# Suggestion statuses that still await the user (badge count): the job is in
# flight or its result awaits accept/reject.
SUGGESTION_ACTIVE_STATUSES = (CommentStatus.RUNNING, CommentStatus.PENDING)
# Review and comment rows that still await the user: not resolved/dismissed.
OPEN_STATUSES = (CommentStatus.OPEN, CommentStatus.ORPHANED)


@dataclass(frozen=True)
class NodeCounts:
    """A node's derived badge counts, all from one grouped `node_comments`
    query per project: open root comments (#182), suggestions awaiting the
    user (#182), open review issues by severity (#310)."""

    open_comments: int = 0
    pending_suggestions: int = 0
    open_major_issues: int = 0
    open_minor_issues: int = 0


@dataclass
class NodeComment:
    """One margin card row (issue #182): a comment/reply, an AI suggestion or
    a reviewer issue on an outline node. `thread_id` is the root row's id (a
    root's own id); `parent_id` is the row replied to (None for a root).
    `anchor` is the W3C text-quote selector dict over the node's
    `content_markdown` (see `api.application.comment_anchors`), None = the
    whole section. Threads are flat: every reply's `parent_id` is the root's
    id, and a reply stores no anchor/status of its own (they are derived from
    the root when presented)."""

    id: uuid.UUID
    project_id: uuid.UUID
    node_id: uuid.UUID
    kind: CommentKind
    author_id: uuid.UUID | None
    anchor: dict | None
    status: CommentStatus
    thread_id: uuid.UUID
    parent_id: uuid.UUID | None
    body_markdown: str
    payload: dict
    created_at: datetime
    updated_at: datetime
    deleted_at: datetime | None = None
    # Set only by a body edit.
    edited_at: datetime | None = None
    # Derived, never persisted - joined in from `users.display_name`.
    author_name: str | None = None


@dataclass
class ReviewRound:
    """One revision round of a section (issue #310, `node_review_rounds`):
    the text before and after it, the issues it answered with their outcome
    (`fixed` | `open` | `unchecked` | `citation_removed`), the serious ones it introduced, and the
    word-level hunks `before` -> `after` (code-point offsets into `before`).
    `kept` false: the engine undid the round, the text stayed `before` (issue
    #319); the outcomes then describe the discarded `after`."""

    id: uuid.UUID
    project_id: uuid.UUID
    node_id: uuid.UUID
    run_id: uuid.UUID | None
    round: int
    before_markdown: str
    after_markdown: str
    summary: str
    issues: list[dict]
    new_issues: list[dict]
    hunks: list[dict]
    created_at: datetime
    kept: bool = True


class VersionKind(str, enum.Enum):
    """What wrote a section's text (issue #364)."""

    EARLIER = "earlier"  # the text before the first recorded change
    RUN = "run"
    EDIT = "edit"
    SUGGESTION = "suggestion"
    RESTORE = "restore"


@dataclass
class SectionVersion:
    """One text a section held (`section_versions`): who wrote it and how.
    `updated_at` moves when later autosaves of the same editing session are
    folded into it; `author_name` is filled when listed."""

    id: uuid.UUID
    project_id: uuid.UUID
    node_id: uuid.UUID
    kind: VersionKind
    content_markdown: str
    author_id: uuid.UUID | None
    run_id: uuid.UUID | None
    suggestion_id: uuid.UUID | None
    restored_from: str | None
    created_at: datetime
    updated_at: datetime
    author_name: str | None = None
    edit_session: str | None = None


@dataclass
class RevisionEvent:
    """One progress event of a revision job (stages `retrieve`, `revise`,
    `diff` from `engine.revise`); `seq` is 1-based per suggestion."""

    seq: int
    ts: datetime
    level: str
    stage: str
    message: str
    payload: dict | None = None


@dataclass
class RevisionJob:
    """Liveness record of a running revision (see `RevisionJobRecord`)."""

    comment_id: uuid.UUID
    owner: str
    heartbeat_at: datetime
    cancel_requested: bool = False


class FileKind(str, enum.Enum):
    upload = "upload"
    artifact = "artifact"


class File(Base):
    __tablename__ = "files"

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    storage_key: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    filename: Mapped[str] = mapped_column(Text, nullable=False)
    content_type: Mapped[str] = mapped_column(Text, nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    sha256: Mapped[str] = mapped_column(CHAR(64), nullable=False, index=True)
    kind: Mapped[FileKind] = mapped_column(
        SqlEnum(FileKind, name="file_kind", native_enum=True), nullable=False
    )
    kb_eligible: Mapped[bool] = mapped_column(Boolean, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )
    # Issue #341: who uploaded it; NULL for run artifacts and for uploads from
    # before this was recorded.
    uploaded_by: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )


class RunKind(str, enum.Enum):
    full = "full"
    regenerate_section = "regenerate_section"
    export = "export"
    # Issue #185: an outline proposal (`--plan-only`); writes nothing back.
    plan = "plan"
    # Issue #386 (A4): the citation check of sections as they now stand
    # (`--check-citations`); writes back only evidence and check cards.
    citation_check = "citation_check"
    # Issue #449: the summary and key terms of chapters as their text now stands
    # (`--draft-digests`); writes back only those digests.
    digest = "digest"
    # Issue #459: the text alternatives of the figures the book places (`--draft-alt-texts`).
    alt_text = "alt_text"


# Runs that take one request beside a key's budget for runs, one at a time per project, per
# person and on the shared key (issue #386): they read the text as it stands and write little back.
LIGHT_RUN_KINDS = (RunKind.citation_check, RunKind.digest, RunKind.alt_text)


class RunStatus(str, enum.Enum):
    queued = "queued"
    running = "running"
    succeeded = "succeeded"
    failed = "failed"
    cancelled = "cancelled"


@dataclass
class RunOptions:
    """Generation options for one book-mode CLI run.

    This is the API's own vocabulary for "how to run the CLI" — it is
    translated into concrete `main.py` flags in exactly one place,
    `api/infrastructure/cli/book_command.py:build_command`. Nothing outside
    that module should know or care what the underlying CLI flags are.
    """

    outline: Literal["project", "generate"]
    output_format: Literal["markdown", "latex", "pdf", "docx"] = "markdown"
    allow_subdivision: bool = True
    enable_web_rag: bool = False
    audit_book: bool = False
    audit_book_mode: Literal["off", "warn", "strict"] = "warn"
    legacy_tex: bool = False
    rebuild_kb: bool = False
    fail_fast_schema: bool = False
    resume: bool = False
    # Re-run that only re-exports TeX/PDF from already-generated Markdown,
    # without regenerating section content. There is no dedicated CLI flag
    # for this (`book_command.build_command` never reads it) - the effect
    # comes entirely from `resume=True` plus `GenerationService` not
    # deleting any `sections/<key>.md` before invoking the CLI, so it skips
    # every section and only rebuilds the requested export format.
    export_tex_only: bool = False
    # Set on a `regenerate_section` run's own `RunOptions` (issue #11):
    # appended as a "Writing instructions: ..." line to the target node's
    # `summary` in the run's `structure_graph.json` before the CLI runs,
    # since that `summary` is what `book_builder.py:generate_contents`
    # sends the writer agent as `section_summary`. Ignored for every other
    # run kind.
    prompt_modifier: str | None = None
    # Issue #128: resolved at run-creation time by `RunService` to the request's own
    # `llmModel` if given, else the project's `llm_model` - `book_command.build_command` sets
    # `AUTOGENBOOK_LLM_MODEL` in the CLI subprocess env from this, overriding any parent-provided
    # value. `None` only for a run row persisted before this field existed (tolerated by
    # `_run_options_from_json`'s dataclass-default fallback) - `RunService`'s read paths
    # (`get`/`list`) backfill it from the project/deployment default before it ever reaches a
    # client, so `RunOptionsOut.llmModel` is always a concrete string on the wire.
    llm_model: str | None = None
    # Issue #176: the project's CSL style id when the run was queued (every run
    # kind takes the project's current one, so a re-export after a style change
    # renders in the new style); None = the engine's default for the language.
    citation_style: str | None = None
    # Issue #249: copied from the project at run creation (`--extended-reviews`).
    extended_reviews: bool = False
    # Issue #384: exports close with a statement of how AI was used (`ai_use.json`, `--ai-use`).
    ai_statement: bool = False
    # Issue #185, `plan` runs only: propose one node's sections (its cli key
    # when the run was queued) instead of a whole outline; the author's draft
    # or syllabus to build on; the author's instruction for the proposal.
    plan_only: bool = False
    plan_node_key: str | None = None
    plan_hint: str | None = None
    plan_instruction: str | None = None
    # Issue #386 (A4), `citation_check` runs only: check the citations of these
    # sections (cli keys when the run was queued; empty = every section).
    check_citations: bool = False
    check_keys: list[str] = field(default_factory=list)
    # Issue #449: copied from the project's `chapter_digests` at run creation: runs draft the
    # chapters' digests they write (`--digests`), exports print the current ones. `digest` runs
    # draft these chapters (cli keys when the run was queued; empty = every chapter with text); a
    # `regenerate_section` run with `digests` drafts only its section's chapter (issue #484).
    digests: bool = False
    draft_digests: bool = False
    digest_keys: list[str] = field(default_factory=list)
    # Each requested chapter's digest hash when the run was queued ("" for none): the import
    # writes a draft only over a digest nobody changed since.
    digest_bases: dict[str, str] = field(default_factory=dict)
    # Issue #459, `alt_text` runs: draft these figures' text alternatives (figure keys; empty = every
    # placed figure without a confirmed one), and whether they were asked for one by one (then a
    # confirmed one is redrafted too).
    draft_alt_texts: bool = False
    figure_keys: list[str] = field(default_factory=list)
    alt_texts_asked: bool = False
    # What each drafted figure's text alternative was when the run was queued (`alt_basis`).
    alt_bases: dict[str, str] = field(default_factory=dict)


@dataclass
class RunEvent:
    """One structured progress event parsed out of a CLI subprocess run."""

    seq: int
    ts: datetime
    level: str
    stage: str
    message: str
    payload: dict[str, Any] | None = None


class ArtifactKind(str, enum.Enum):
    markdown = "markdown"
    tex = "tex"
    pdf = "pdf"
    # Issue #364: the Word export.
    docx = "docx"
    structure_graph = "structure_graph"
    book_structure = "book_structure"
    section = "section"
    section_review = "section_review"
    kb_sources = "kb_sources"
    run_meta = "run_meta"
    llm_usage = "llm_usage"
    audit_report = "audit_report"
    log = "log"
    bib = "bib"
    # Issue #187: `<name>.zip`, the Markdown document with its `figures/`.
    markdown_bundle = "markdown_bundle"
    other = "other"


@dataclass
class RunArtifact:
    """One file a run produced, uploaded to object storage as a `File`
    (`kind=artifact`) and indexed here by its path within the run's work
    directory - `relative_path` is what `GET /runs/{id}/artifacts` shows and
    `api.infrastructure.cli.artifacts` classifies it from."""

    id: uuid.UUID
    run_id: uuid.UUID
    file_id: uuid.UUID
    kind: ArtifactKind
    relative_path: str


@dataclass
class Run:
    """One book-mode CLI execution: a queue entry plus its outcome.

    `options` is this run's own snapshot of `RunOptions` (never re-read from
    the project afterward), so a run started before a project setting
    changed keeps running/reporting under the options it was actually
    launched with.
    """

    id: uuid.UUID
    project_id: uuid.UUID
    kind: RunKind
    status: RunStatus
    options: RunOptions
    base_run_id: uuid.UUID | None
    target_node_id: uuid.UUID | None
    # The target node's `status` immediately before this `regenerate_section`
    # run started (`RunService.regenerate_node` sets it to `drafting` at
    # creation and stashes the prior value here) - `GenerationService`
    # restores it if the run doesn't succeed. `None` for every other kind.
    target_node_previous_status: NodeStatus | None
    work_dir: str
    exit_code: int | None
    error: str | None
    cancel_requested: bool
    locked_by: str | None
    heartbeat_at: datetime | None
    queued_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    total_tokens: int | None
    total_cost_usd: float | None
    started_by: uuid.UUID | None = None
    # The CLI's original error text when `error` was rewritten into a
    # user-facing message by `api.application.run_errors.describe_cli_failure`
    # (an LLM endpoint failure such as a blocked model); `None` when `error`
    # already *is* the original text. Shown under the message on the run
    # detail page, never in the failure toast.
    error_detail: str | None = None
    # Claims of this row by a worker, counted by `SqlAlchemyRunQueue.claim`
    # and refunded by a graceful `release`; once `RUN_MAX_ATTEMPTS` claims
    # ended with the worker gone, the next claim fails the run (issue #179,
    # `attempts_left`).
    attempts: int = 0
    # Derived, never persisted - see `Project.owner_name`'s docstring; joined
    # in by `SqlAlchemyRunRepository`.
    started_by_name: str | None = None


def attempts_left(attempts_used: int, max_attempts: int) -> bool:
    """Retry rule of the worker's leased queues (runs, source jobs): a row
    whose lease ended without an outcome (its worker died) after
    `attempts_used` claims may be claimed again only while fewer than
    `max_attempts` claims were used. See `api.infrastructure.queue.lease`."""
    return attempts_used < max_attempts


@dataclass
class LlmModelInfo:
    """One model the configured LLM endpoint's `GET /models` offers (issue #128) -
    `id` is what a project/run's `llm_model` actually stores and what
    `AUTOGENBOOK_LLM_MODEL` is set to; `name` is a human-readable label some
    endpoints (e.g. OpenRouter) also return, `None` on ones that don't."""

    id: str
    name: str | None = None


class DigestOrigin(str, enum.Enum):
    """Who wrote a chapter digest's text as it stands (issue #449)."""

    SYSTEM = "system"
    PERSON = "person"


class DigestVersionKind(str, enum.Enum):
    RUN = "run"
    EDIT = "edit"
    RESTORE = "restore"


@dataclass
class ChapterDigest:
    """A chapter's summary and key terms (issue #449): `terms` are
    `{term, definition, nodeId, support?}` dicts, `nodeId` the section the term points
    to (None: nowhere). `basis` is `engine.digest.basis_hash` of the chapter text it
    was drafted from; `checks` the engine's counts of what it drafted, kept and dropped."""

    id: uuid.UUID
    project_id: uuid.UUID
    node_id: uuid.UUID
    summary: str
    terms: list[dict[str, Any]]
    origin: DigestOrigin
    edited_by: uuid.UUID | None
    edited_at: datetime | None
    basis: str
    checks: dict[str, Any]
    run_id: uuid.UUID | None
    created_at: datetime
    updated_at: datetime
    deleted_at: datetime | None = None
    # Derived, never persisted: `users.display_name` of `edited_by`.
    edited_by_name: str | None = None


@dataclass
class ChapterDigestVersion:
    id: uuid.UUID
    digest_id: uuid.UUID
    project_id: uuid.UUID
    kind: DigestVersionKind
    origin: DigestOrigin
    summary: str
    terms: list[dict[str, Any]]
    author_id: uuid.UUID | None
    run_id: uuid.UUID | None
    edit_session: str | None
    created_at: datetime
    updated_at: datetime
    author_name: str | None = None
    # A run's draft: the basis and the engine's checks it came with.
    basis: str = ""
    checks: dict[str, Any] = field(default_factory=dict)
