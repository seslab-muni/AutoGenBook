from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Literal

from pydantic import AfterValidator, ConfigDict, Field, model_validator

from api.application.comment_anchors import CONTEXT_LEN
from api.domain.models import CommentKind, CommentStatus
from api.presentation.schemas.common import BaseSchema, _require_non_blank


MAX_BODY_LEN = 20_000
MAX_QUOTE_LEN = 20_000


def _no_nul(value: str) -> str:
    # Postgres text columns reject NUL (a 500 at insert); refuse it up front.
    if "\x00" in value:
        raise ValueError("must not contain NUL characters")
    return value


BodyStr = Annotated[
    str,
    Field(min_length=1, max_length=MAX_BODY_LEN),
    AfterValidator(_require_non_blank),
    AfterValidator(_no_nul),
]


class CommentAnchorIn(BaseSchema):
    """Request anchor: a W3C text-quote selector over the node's
    `contentMarkdown`. `start`/`end` are Unicode code-point offsets (not UTF-16
    units), `end` exclusive; both null = unknown/orphaned. The server
    re-resolves it (`api.application.comment_anchors.resolve_anchor`) and
    refreshes `prefix`/`suffix` from the content."""

    model_config = ConfigDict(extra="forbid")

    quote: Annotated[str, Field(min_length=1, max_length=MAX_QUOTE_LEN), AfterValidator(_no_nul)]
    prefix: Annotated[str, Field(max_length=CONTEXT_LEN), AfterValidator(_no_nul)] = ""
    suffix: Annotated[str, Field(max_length=CONTEXT_LEN), AfterValidator(_no_nul)] = ""
    start: int | None = Field(default=None, ge=0)
    end: int | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def _offsets_consistent(self) -> "CommentAnchorIn":
        if (self.start is None) != (self.end is None):
            raise ValueError("start and end must both be set or both be null")
        if self.start is not None and self.end is not None:
            if self.end <= self.start:
                raise ValueError("end must be greater than start")
            if self.end - self.start != len(self.quote):
                raise ValueError("end - start must equal the quote's length in code points")
        return self


def _lenient_str(value: object) -> str:
    return value if isinstance(value, str) else ""


def _lenient_offset(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


class CommentAnchorOut(BaseSchema):
    """Response anchor. Deliberately unable to fail: stored anchors (e.g. from
    a fuzzy re-anchor, which rewrites `quote` to the text actually matched, or
    the reviewer import) always serialise. None of the request rules apply;
    a missing/wrong-typed `quote`/`prefix`/`suffix` becomes `""` and bad or
    partial `start`/`end` degrade to null (orphaned)."""

    model_config = ConfigDict(extra="ignore")

    quote: str = ""
    prefix: str = ""
    suffix: str = ""
    start: int | None = None
    end: int | None = None

    @model_validator(mode="before")
    @classmethod
    def _sanitise(cls, data: object) -> object:
        if not isinstance(data, dict):
            return {}
        start, end = _lenient_offset(data.get("start")), _lenient_offset(data.get("end"))
        if start is None or end is None or end < start:
            start = end = None
        return {
            "quote": _lenient_str(data.get("quote")),
            "prefix": _lenient_str(data.get("prefix")),
            "suffix": _lenient_str(data.get("suffix")),
            "start": start,
            "end": end,
        }


class Comment(BaseSchema):
    id: uuid.UUID
    project_id: uuid.UUID
    node_id: uuid.UUID
    kind: CommentKind
    author_id: uuid.UUID | None
    author_name: str | None = None
    anchor: CommentAnchorOut | None
    status: CommentStatus
    thread_id: uuid.UUID
    parent_id: uuid.UUID | None
    body_markdown: str
    payload: dict
    created_at: datetime
    updated_at: datetime
    # Set only when the body was edited.
    edited_at: datetime | None = None


class CommentCreate(BaseSchema):
    model_config = ConfigDict(extra="forbid")

    body_markdown: BodyStr
    anchor: CommentAnchorIn | None = None
    parent_id: uuid.UUID | None = None


class CommentUpdate(BaseSchema):
    model_config = ConfigDict(extra="forbid")

    body_markdown: BodyStr


class CommentResolve(BaseSchema):
    model_config = ConfigDict(extra="forbid")

    resolved: bool = True


class ReviewFirstIssue(BaseSchema):
    """The open issue a reader meets first: majors before minors, then the
    margin's order (whole-section issues, then by position in the text)."""

    comment_id: uuid.UUID
    # The reviewer's type as imported (`coverage`, `consistency:term`, ...).
    type: str
    severity: Literal["major", "minor"]
    # The issue's description, whitespace-collapsed and cut to 280 characters.
    description: str


class ReviewOverviewSection(BaseSchema):
    node_id: uuid.UUID
    first_issue: ReviewFirstIssue


class ReviewIssueTypeCount(BaseSchema):
    # The type family, lower case: `consistency:term` counts as `consistency`.
    type: str
    major: int
    minor: int


class ReviewCitationCounts(BaseSchema):
    """Issue #386 (A3b): the book's citations by the status its chips show - the automatic
    citation check's verdicts, never a person's verification - and its open unsupported claims.
    A verdict counts only while the paragraph it judged stands unchanged."""

    checked: int
    partial: int
    flagged: int
    unchecked: int
    unsupported_claims: int


class ReviewOverview(BaseSchema):
    """What the outline does not carry for the book-wide review view (issue
    #310). Per-node open counts by severity are `OutlineNode.
    openMajorIssueCount`/`openMinorIssueCount`; the tree, pages and reviewed
    state (`reviewSummary`) are the outline's too."""

    # One entry per live section that has open review issues (no order).
    sections: list[ReviewOverviewSection]
    # Open issues of the project by type family, most frequent first.
    types: list[ReviewIssueTypeCount]
    # Issue #386 (A3b): the citations by chip status, and the open unsupported claims.
    citations: ReviewCitationCounts


class ReviewRoundRepair(BaseSchema):
    """What the engine's repair of an unsupported citation changed (A2b)."""

    before: str
    after: str
    new_key: str = ""


class ReviewRoundIssue(BaseSchema):
    """A reviewer issue the round answered (issue #310)."""

    # 1-based, as the verifier saw it.
    number: int
    type: str
    severity: Literal["major", "minor"]
    description: str
    required_fix: str
    quote: str
    # The quote in the round's `before` (code points; null: whole section or not found).
    start: int | None = None
    end: int | None = None
    # The verifier's verdict on the revised text; `unchecked`: none given (kept open);
    # `citation_removed` (issue #363): the round removed a citation the citation check
    # found unsupported and kept the sentence uncited - not fixed: the sentence is an
    # open `unsupported_claim` card.
    # `recited` / `rewritten` (A2b): the engine repaired the unsupported citation before the
    # reviser - cited another excerpt of the project's sources the check found states the sentence,
    # or rewrote the sentence to what its cited excerpt states (see `repair`).
    outcome: Literal["fixed", "open", "unchecked", "citation_removed", "recited", "rewritten"]
    # Unfixed (or citation removed): what is still missing, and where it still is in `after`.
    note: str = ""
    open_start: int | None = None
    open_end: int | None = None
    # The section's live review card for this issue (same type and description; for a
    # removed citation, the `unsupported_claim` card on its sentence), if any.
    comment_id: uuid.UUID | None = None
    comment_status: CommentStatus | None = None
    # A2b, `recited` / `rewritten`: the sentence before and after the repair, and the key cited instead.
    repair: ReviewRoundRepair | None = None


class ReviewRoundNewIssue(BaseSchema):
    """A serious problem the round introduced; offsets into `after`."""

    type: str
    severity: Literal["major", "minor"]
    description: str
    required_fix: str
    start: int | None = None
    end: int | None = None


class TextHunk(BaseSchema):
    """One word-level edit turning one text into another (`engine.util.textdiff`):
    `old[start:end] == removed` (code points), replaced by `added`."""

    start: int
    end: int
    removed: str
    added: str


class ReviewRoundOut(BaseSchema):
    round: int
    run_id: uuid.UUID | None
    summary: str
    before: str
    after: str
    hunks: list[TextHunk]
    issues: list[ReviewRoundIssue]
    new_issues: list[ReviewRoundNewIssue]
    # False: the engine undid the round because it left the section worse (issue #319); the
    # text stayed `before`, and `after`/the outcomes are what the discarded revision did.
    kept: bool


class ReviewRounds(BaseSchema):
    """What the revision rounds of a section did (issue #310), oldest first;
    empty for a section never revised (or reviewed before rounds were kept)."""

    rounds: list[ReviewRoundOut]
