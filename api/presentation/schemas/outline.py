from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import ConfigDict, Field, field_validator, model_validator

from api.domain.models import MathLevel, NodeStatus, RunStatus, SourceScope
from api.presentation.schemas.comments import TextHunk
from api.presentation.schemas.common import BaseSchema, NonBlankStr
from engine.retrieval.ids import kb_source_of


class RagCitation(BaseSchema):
    """One citation key a section's text cites, as the last run's graph import
    recorded it (`graph_import._extract_citations`). Read-only."""

    id: str  # the key as written in `contentMarkdown`, e.g. `kb_<kbSourceId>_page_3_1`
    source_doc: str = ""  # the source's file name
    section_snippet: str = ""
    page_number: int | None = None
    relevance_score: float | None = None
    # The `Source.kbSourceId` the key cites; null for a web reference.
    kb_source_id: str | None = None

    @model_validator(mode="before")
    @classmethod
    def _tolerate_stored_rows(cls, data: Any) -> Any:
        """Stored rows are free-form JSON (rows imported before #174 hold the
        page as a string, may hold nulls, and lack `kbSourceId`): coerce
        rather than fail the whole outline response."""
        if not isinstance(data, dict):
            return data
        row = dict(data)
        row["id"] = str(row.get("id") or "")
        for name in ("sourceDoc", "sectionSnippet"):
            row[name] = row.get(name) if isinstance(row.get(name), str) else ""
        row["pageNumber"] = _as_page(row.get("pageNumber"))
        score = row.get("relevanceScore")
        row["relevanceScore"] = score if isinstance(score, (int, float)) and not isinstance(score, bool) else None
        if not isinstance(row.get("kbSourceId"), str):
            row["kbSourceId"] = kb_source_of(row["id"])
        return row


class CitationCheck(BaseSchema):
    """One citation of a key as the run's citation check saw it (issue #367):
    the block it stands in - the paragraph, the list item after its bullet, the
    line - exactly as the imported text had it (`span`; the marker starts at
    `at`, in code points), and the verdict - `supported`, `partial` (the point
    is there, a detail is not: not flagged) or `unsupported`; null when the
    check did not judge it. A `span` that is no longer a whole block of the
    current text means the block was edited since: not checked. `excerpt`:
    the text this citation read, when it differs from the key's (an over-long
    chunk's window depends on the sentence); empty: the key's."""

    span: str
    at: int
    verdict: Literal["supported", "partial", "unsupported"] | None = None
    excerpt: str = ""


class CitationEvidence(RagCitation):
    """A `RagCitation` with what stands behind it (issue #367): the excerpt the
    key names, as the engine read it for the check (empty: a key that names a
    whole source, or imported before the run recorded it), and its checks."""

    excerpt: str = ""
    checks: list[CitationCheck] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def _tolerate_stored_evidence(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        row = dict(data)
        row["excerpt"] = row.get("excerpt") if isinstance(row.get("excerpt"), str) else ""
        checks = row.get("checks") if isinstance(row.get("checks"), list) else []
        row["checks"] = [
            c for c in checks
            if isinstance(c, dict) and isinstance(c.get("span"), str) and isinstance(c.get("at"), int)
            and not isinstance(c.get("at"), bool) and c.get("verdict") in ("supported", "partial", "unsupported", None)
            and isinstance(c.get("excerpt", ""), str)
        ]
        return row


class SectionCitationEvidence(BaseSchema):
    citations: list[CitationEvidence] = Field(default_factory=list)


def _as_page(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        try:
            return int(value.strip())
        except ValueError:
            return None
    return None


class OutlineNodeHead(BaseSchema):
    """`OutlineNode` without its heavy fields (`subPrompt`, `contentMarkdown`, `contentLatex`,
    `ragCitations`, `reviewerNotes`, `reviewSummary`): `GET /outline?fields=head` (issue #445). A
    client that holds the full row whose `rev` equals this one's keeps its heavy fields and takes
    the rest from here; for any other row it asks for the full rows (`?ids=`)."""

    id: uuid.UUID
    parent_id: uuid.UUID | None
    order_index: int
    cli_key: str | None = None
    title: str
    summary: str
    level: int
    section_number: str
    status: NodeStatus
    target_pages: float
    word_budget: int
    actual_words: int
    equation_density_level: int = Field(ge=1, le=5)
    math_level: MathLevel
    reviewer_score: float | None = None
    content_locked: bool
    source_scope: SourceScope
    source_ids: list[uuid.UUID]
    open_comment_count: int = 0
    pending_suggestion_count: int = 0
    open_major_issue_count: int = 0
    open_minor_issue_count: int = 0
    # A digest of the heavy fields; it changes whenever any of them does.
    rev: str
    created_at: datetime
    updated_at: datetime


class OutlineNode(BaseSchema):
    """Flat shape - one row, addressed by `parentId` + `orderIndex`.

    `level`, `sectionNumber` and `cliKey` returned here are always the
    current tree shape's derived value (`api.domain.outline.
    assign_positions`), never a client-supplied one - a client can't set any
    of the three (`OutlineNodeCreate`/`OutlineNodeUpdate` don't accept them).
    The `cli_key` *column*, unlike `level`/`section_number`, is genuinely
    persisted for a node a run has imported/regenerated (`graph_import.py`'s
    `_new_node`) - `RunService.regenerate_node` reads that stored value back
    to detect outline drift since the node's base run. See `graph_import.
    py`'s module docstring for the full read/write story.
    """

    id: uuid.UUID
    parent_id: uuid.UUID | None
    order_index: int
    cli_key: str | None = None
    title: str
    summary: str
    level: int
    section_number: str
    status: NodeStatus
    target_pages: float
    word_budget: int
    actual_words: int
    equation_density_level: int = Field(ge=1, le=5)
    math_level: MathLevel
    sub_prompt: str | None = None
    content_markdown: str
    content_latex: str
    rag_citations: list[RagCitation] = Field(default_factory=list)
    reviewer_score: float | None = None
    reviewer_notes: str | None = None
    # Issue #182: the section's latest reviewer verdict, written by the graph
    # import: `{okToKeep, issueCount, suggestedEdits[], retrievalQueries[],
    # runId, reviewedAt}`; null = never reviewed. Read-only. The individual
    # issues are `kind=review` comments.
    review_summary: dict | None = None
    # Issue #113: keep this leaf's `contentMarkdown` as-is across full runs
    # (it is still used as context for the sections generated after it).
    # Only a leaf with non-blank content can be locked.
    content_locked: bool
    # Issue #138: which project sources this node's sections retrieve from.
    # `inherit` = nearest ancestor's scope (all sources at the top level).
    # `sourceIds` is non-empty only when `sourceScope` is `selected`.
    source_scope: SourceScope
    source_ids: list[uuid.UUID]
    # Issue #182 outline badges. `openCommentCount`: root comment threads not
    # yet resolved (open or orphaned); `pendingSuggestionCount`: suggestion rows
    # that are `running` or `pending`. Soft-deleted rows are not counted.
    open_comment_count: int = 0
    pending_suggestion_count: int = 0
    # Issue #310: this node's own open (not dismissed) `kind=review` issues by
    # severity; a parent's roll-up is the client's. Not counted in the badges.
    open_major_issue_count: int = 0
    open_minor_issue_count: int = 0
    # sha256 hex of the UTF-8 `contentMarkdown` (the same hash as a suggestion's
    # `baseContentHash`). Only on the single-node responses (GET/PATCH node,
    # accept); null in lists and trees. Send it back as `expectedContentHash`.
    content_hash: str | None = None
    # Issue #445: a digest of the heavy fields (`subPrompt`, `contentMarkdown`, `contentLatex`,
    # `ragCitations`, `reviewerNotes`, `reviewSummary`), the same as `OutlineNodeHead.rev`.
    rev: str | None = None
    created_at: datetime
    updated_at: datetime


class OutlineNodeTree(OutlineNode):
    """`OutlineNode` with nested `children` instead of `parentId`/`orderIndex`."""

    children: list["OutlineNodeTree"] = Field(default_factory=list)


class OutlineNodeCreate(BaseSchema):
    model_config = ConfigDict(extra="forbid")

    # Issue #185: a client may mint the id (an optimistic row); 409 if taken.
    id: uuid.UUID | None = None
    parent_id: uuid.UUID | None = None
    title: NonBlankStr
    order_index: int | None = None
    summary: str = ""
    target_pages: float | None = None
    sub_prompt: str | None = None
    math_level: MathLevel = MathLevel.RIGOROUS
    equation_density_level: int | None = Field(default=None, ge=1, le=5)


class OutlineNodeUpdate(BaseSchema):
    """Partial update of mutable fields. `level`, `sectionNumber`, `cliKey`
    and `actualWords` are server-derived - sending any of them (or any other
    unknown key) is rejected with 422."""

    model_config = ConfigDict(extra="forbid")

    parent_id: uuid.UUID | None = None
    order_index: int | None = None
    title: str | None = None
    summary: str | None = None
    status: NodeStatus | None = None
    target_pages: float | None = None
    word_budget: int | None = None
    equation_density_level: int | None = Field(default=None, ge=1, le=5)
    math_level: MathLevel | None = None
    sub_prompt: str | None = None
    content_markdown: str | None = None
    # Optimistic precondition for a `contentMarkdown` write: the `contentHash`
    # of the text this edit was based on; 409 `content_conflict` on mismatch.
    expected_content_hash: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    # Issue #364: the editor instance making a `contentMarkdown` write. One person's
    # saves from one instance fold into one history version per editing session.
    edit_session: str | None = Field(default=None, min_length=1, max_length=64)
    content_latex: str | None = None
    reviewer_score: float | None = None
    reviewer_notes: str | None = None
    # Issue #113. `true` is rejected with 422 on a node with blank
    # `contentMarkdown` and with 409 on a node that has children; blanking
    # `contentMarkdown` on a locked node clears the lock in the same write.
    content_locked: bool | None = None
    # Issue #138. Setting `sourceScope` to anything but `selected` clears
    # `sourceIds`; `selected` requires at least one id of a live source of
    # this project (422 otherwise). `sourceIds` alone keeps the scope.
    source_scope: SourceScope | None = None
    source_ids: list[uuid.UUID] | None = None


    @field_validator("content_markdown")
    @classmethod
    def _content_markdown_not_null(cls, value: str | None) -> str | None:
        # The column is NOT NULL: clear a section with "" (an explicit null used to be a 500).
        if value is None:
            raise ValueError("must be a string (send \"\" to clear the section)")
        return value


class OutlineTreeReplaceNode(BaseSchema):
    """One node of a full outline replacement, nested (issue #185). With
    `id` (a live or soft-deleted node of this project) the node is kept -
    content, comments, locks and every field left out here stay as they
    are; without one it is new. Omitting `targetPages` (or sending null) on
    a new node fills it from the project's page budget."""

    model_config = ConfigDict(extra="forbid")

    id: uuid.UUID | None = None
    title: NonBlankStr
    summary: str = ""
    target_pages: float | None = Field(default=None, gt=0, le=2000)
    sub_prompt: str | None = None
    math_level: MathLevel = MathLevel.RIGOROUS
    equation_density_level: int | None = Field(default=None, ge=1, le=5)
    children: list["OutlineTreeReplaceNode"] = Field(default_factory=list)


OutlineTreeReplace = list[OutlineTreeReplaceNode]


class OutlineParseRequest(BaseSchema):
    """Exactly one of `text` (pasted) or `fileId` (an uploaded file:
    .txt/.md/.docx/.pdf/.pptx/.json)."""

    model_config = ConfigDict(extra="forbid")

    text: str | None = Field(default=None, max_length=200_000)
    file_id: uuid.UUID | None = None

    @model_validator(mode="after")
    def _exactly_one(self) -> "OutlineParseRequest":
        if (self.text is None) == (self.file_id is None):
            raise ValueError("send exactly one of text or fileId")
        return self


class SectionCompareRequest(BaseSchema):
    """A text to compare with the section's stored text (issue #364): an
    editor's unsaved draft, or an earlier version of the section."""

    model_config = ConfigDict(extra="forbid")

    text: str = Field(max_length=2_000_000)


class SectionCompare(BaseSchema):
    """The section's stored text (`contentMarkdown`, or a LaTeX-only section's
    `contentLatex`) with its hash, and the word-level edits (`hunks`,
    code-point offsets into `content`) that turn it into the text sent: what
    saving that text over the stored one would change."""

    content: str
    content_hash: str
    hunks: list[TextHunk]


class SectionVersion(BaseSchema):
    """One earlier text of a section (issue #364). `kind`: `run` (what a run
    wrote, after its review), `draft` (the run's text before its review), `review`
    (the text after revision round `round`), `edit` (a person's saves, one per
    editing session), `suggestion` (an accepted suggestion), `restore` (a restore
    of the entry `restoredFrom`), `earlier` (the text before history began).
    `author` is who wrote it - for a run's texts, who started the run. `current`
    marks the newest entry whose text is the section's text now."""

    id: str
    kind: Literal["earlier", "run", "draft", "review", "edit", "suggestion", "restore"]
    author_id: uuid.UUID | None
    author_name: str | None
    run_id: uuid.UUID | None
    round: int | None
    restored_from: str | None
    created_at: datetime
    updated_at: datetime
    words: int
    content_hash: str
    current: bool


class SectionVersions(BaseSchema):
    """A section's history, newest first."""

    items: list[SectionVersion]


class SectionVersionDetail(SectionVersion):
    content_markdown: str


class SectionRestoreRequest(BaseSchema):
    """`expectedContentHash`: the `contentHash` of the text the author sees now,
    as on a save (409 `content_conflict` if the section changed since). Required:
    a restore never replaces a text its author has not seen."""

    model_config = ConfigDict(extra="forbid")

    expected_content_hash: str = Field(pattern=r"^[0-9a-f]{64}$")


class OutlineDraftNode(BaseSchema):
    """One node of a draft diffed against the current outline: `added` (no
    counterpart), `matched` (continues node `id`; `renamedFrom` when the
    title changed, `moved` when the parent did) or `removed` (a current node
    nothing matched, at its old place - leave it out of the `PUT` to delete
    it, keep it to keep it). `targetPages` is null when the input stated no
    budget; `PUT /outline` fills those."""

    id: uuid.UUID | None = None
    title: str
    summary: str
    target_pages: float | None = None
    state: Literal["added", "matched", "removed"]
    renamed_from: str | None = None
    moved: bool = False
    children: list["OutlineDraftNode"] = Field(default_factory=list)


class OutlineDraft(BaseSchema):
    nodes: list[OutlineDraftNode]
    # `depth_clamped`: levels below `maxOutlineLevels` were folded into their
    # parent's summary; `truncated`: cut at the node limit; `empty`: nothing found.
    warnings: list[Literal["depth_clamped", "truncated", "empty"]]


class OutlineProposalRequest(BaseSchema):
    """Issue #185. Without `nodeId` the whole outline is proposed; with it,
    that node's sections. `hint`: the author's draft or syllabus to build on
    (a whole-outline proposal builds on the current outline when there is
    none); `instruction`: what the author wants of this proposal."""

    model_config = ConfigDict(extra="forbid")

    node_id: uuid.UUID | None = None
    hint: str | None = Field(default=None, max_length=20_000)
    instruction: str | None = Field(default=None, max_length=500)


class OutlineProposal(BaseSchema):
    """A proposal so far, diffed against the current outline like a parsed
    import (`OutlineDraftNode`); empty `nodes` until the first chapters land.
    Poll until `status` is terminal; apply with `PUT /outline` + `If-Match`."""

    status: RunStatus
    error: str | None = None
    nodes: list[OutlineDraftNode]
