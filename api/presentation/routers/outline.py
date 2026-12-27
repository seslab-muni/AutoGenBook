from __future__ import annotations

import hashlib
import re
import uuid

from fastapi import APIRouter, Depends, Header, Query, Response, status

from api.application.outline import OutlineService
from api.application.outline_import import OutlineImportService
from api.application.revision_apply import content_hash
from api.core.errors import PreconditionFailed, ValidationFailed
from api.domain.models import OutlineNode as OutlineNodeDomain
from api.domain.outline import OutlineTree, heavy_rev
from api.application.runs import RunService
from api.domain.models import User
from api.application.access import AccessService, Capability, ProjectAccess
from api.presentation.access import get_access_service, project_rule
from api.presentation.deps import get_outline_import_service, get_outline_service, get_run_service
from api.presentation.schemas.runs import Run, run_to_schema
from api.presentation.schemas.common import Page
from api.presentation.schemas.outline import (
    CitationEvidence,
    OutlineDraft,
    OutlineDraftNode,
    OutlineNode,
    OutlineNodeCreate,
    OutlineNodeHead,
    OutlineNodeTree,
    OutlineNodeUpdate,
    OutlineParseRequest,
    OutlineProposal,
    OutlineProposalRequest,
    OutlineTreeReplaceNode,
    SectionCitationEvidence,
    SectionCompare,
    SectionCompareRequest,
    SectionRestoreRequest,
    SectionVersion,
    SectionVersionDetail,
    SectionVersions,
)
from api.application.section_history import HistoryEntry
from api.presentation.schemas.comments import TextHunk
from engine.outline import MergedNode

router = APIRouter(prefix="/projects/{project_id}/outline", tags=["outline"])

# Outline trees are read/edited as a whole by the UI (unlike files/projects,
# there's no natural "page" of a document's own outline); default the window
# large enough that a realistic book/paper outline never gets truncated
# while still bounding worst-case payload size.
_DEFAULT_LIST_LIMIT = 1000


def to_schema(node: OutlineNodeDomain) -> OutlineNode:
    return OutlineNode(
        id=node.id,
        parent_id=node.parent_id,
        order_index=node.order_index,
        cli_key=node.cli_key,
        title=node.title,
        summary=node.summary,
        level=node.level,
        section_number=node.section_number,
        status=node.status,
        target_pages=node.target_pages,
        word_budget=node.word_budget,
        actual_words=node.actual_words,
        equation_density_level=node.equation_density_level,
        math_level=node.math_level,
        sub_prompt=node.sub_prompt,
        content_markdown=node.content_markdown,
        content_latex=node.content_latex,
        rag_citations=node.rag_citations,
        reviewer_score=node.reviewer_score,
        reviewer_notes=node.reviewer_notes,
        review_summary=node.review_summary,
        content_locked=node.content_locked,
        source_scope=node.source_scope,
        source_ids=node.source_ids,
        open_comment_count=node.open_comment_count,
        pending_suggestion_count=node.pending_suggestion_count,
        open_major_issue_count=node.open_major_issue_count,
        open_minor_issue_count=node.open_minor_issue_count,
        rev=heavy_rev(node),
        created_at=node.created_at,
        updated_at=node.updated_at,
    )


def head_schema(node: OutlineNodeDomain) -> OutlineNodeHead:
    return OutlineNodeHead(
        id=node.id,
        parent_id=node.parent_id,
        order_index=node.order_index,
        cli_key=node.cli_key,
        title=node.title,
        summary=node.summary,
        level=node.level,
        section_number=node.section_number,
        status=node.status,
        target_pages=node.target_pages,
        word_budget=node.word_budget,
        actual_words=node.actual_words,
        equation_density_level=node.equation_density_level,
        math_level=node.math_level,
        reviewer_score=node.reviewer_score,
        content_locked=node.content_locked,
        source_scope=node.source_scope,
        source_ids=node.source_ids,
        open_comment_count=node.open_comment_count,
        pending_suggestion_count=node.pending_suggestion_count,
        open_major_issue_count=node.open_major_issue_count,
        open_minor_issue_count=node.open_minor_issue_count,
        rev=heavy_rev(node),
        created_at=node.created_at,
        updated_at=node.updated_at,
    )


def with_hash(schema: OutlineNode, node: OutlineNodeDomain) -> OutlineNode:
    """Single-node responses carry `contentHash` (one hash of one text)."""
    schema.content_hash = content_hash(node.content_markdown or "")
    return schema


def tree_to_schema(tree: OutlineTree) -> OutlineNodeTree:
    base = to_schema(tree.node)
    return OutlineNodeTree(
        **base.model_dump(),
        children=[tree_to_schema(child) for child in tree.children],
    )


def _etag(version: int) -> str:
    return f'"{version}"'


_IF_MATCH_RE = re.compile(r'^\s*(?:W/)?(?:"(\d{1,9})"|(\d{1,9}))\s*$')


def _expected_version(if_match: str | None) -> int | None:
    """The outline version an `If-Match` header names (`"12"`, `W/"12"`);
    `*` or no header means no precondition."""
    if if_match is None or if_match.strip() == "*":
        return None
    match = _IF_MATCH_RE.match(if_match)
    if match is None:
        raise PreconditionFailed("If-Match must be an outline ETag", code="outline_changed")
    return int(match.group(1) or match.group(2))


async def _current_etag(service: OutlineService, project_id: uuid.UUID) -> str:
    """The outline's version after a write, read back after its commit: a
    client sends it as `If-Match` to undo its own last edit."""
    return _etag((await service.project(project_id)).outline_version)


def draft_to_schema(node: MergedNode) -> OutlineDraftNode:
    return OutlineDraftNode(
        id=uuid.UUID(node.id) if node.id else None,
        title=node.title,
        summary=node.summary,
        target_pages=node.n_pages,
        state=node.state,
        renamed_from=node.renamed_from,
        moved=node.moved,
        children=[draft_to_schema(child) for child in node.children],
    )


# Head lists are polled (issue #445): the browser revalidates them, and an unchanged one is a 304.
_REVALIDATE = "private, no-cache"
# The most rows `ids` may name: a client that needs more takes the whole outline.
_MAX_IDS = 200


def _none_match(if_none_match: str | None, etag: str) -> bool:
    if if_none_match is None:
        return False
    tags = {tag.strip().removeprefix("W/") for tag in if_none_match.split(",")}
    return etag in tags or "*" in tags


@router.get(
    "",
    response_model=Page[OutlineNode] | Page[OutlineNodeTree] | Page[OutlineNodeHead],
    responses={304: {"description": "`fields=head`: the head list the `If-None-Match` ETag names is still current."}},
)
async def list_outline_nodes(
    project_id: uuid.UUID,
    response: Response,
    format: str = Query(default="flat", pattern="^(flat|tree)$"),
    fields: str = Query(default="all", pattern="^(all|head)$"),
    ids: list[uuid.UUID] | None = Query(default=None, max_length=_MAX_IDS),
    limit: int = Query(default=_DEFAULT_LIST_LIMIT, ge=1, le=5000),
    offset: int = Query(default=0, ge=0),
    if_none_match: str | None = Header(default=None),
    service: OutlineService = Depends(get_outline_service),
    access: ProjectAccess = Depends(project_rule(Capability.read)),
) -> Page[OutlineNode] | Page[OutlineNodeTree] | Page[OutlineNodeHead] | Response:
    """`ETag` of a full list is the outline's structural version: send it back as
    `If-Match` on `PUT` to replace only the outline you loaded.

    Issue #445: `fields=head` (flat only) leaves each row's heavy fields out and carries its
    `rev`; its `ETag` names the whole head list, and `If-None-Match` with it answers `304`
    while nothing in it changed. `ids` (flat only, at most 200) returns just those rows, in
    the outline's order, with their positions in the whole outline; `total` is always the whole
    outline's."""
    if format == "tree" and (fields == "head" or ids):
        raise ValidationFailed("fields=head and ids need format=flat", code="outline_format")
    project = await service.project(project_id)
    items, total = await service.list(project_id, format=format)
    if format == "tree":
        response.headers["ETag"] = _etag(project.outline_version)
        tree_items = [tree_to_schema(entry) for entry in items[offset : offset + limit]]
        return Page[OutlineNodeTree](items=tree_items, total=total, limit=limit, offset=offset)
    if ids:
        wanted = set(ids)
        items = [entry for entry in items if entry.id in wanted]
    windowed = items[offset : offset + limit]
    if fields == "head":
        body = Page[OutlineNodeHead](
            items=[head_schema(entry) for entry in windowed], total=total, limit=limit, offset=offset
        ).model_dump_json(by_alias=True)
        etag = f'"h{hashlib.blake2b(body.encode("utf-8"), digest_size=12).hexdigest()}"'
        headers = {"ETag": etag, "Cache-Control": _REVALIDATE}
        if _none_match(if_none_match, etag):
            return Response(status_code=status.HTTP_304_NOT_MODIFIED, headers=headers)
        return Response(content=body, media_type="application/json", headers=headers)
    response.headers["ETag"] = _etag(project.outline_version)
    flat_items = [to_schema(entry) for entry in windowed]
    return Page[OutlineNode](items=flat_items, total=total, limit=limit, offset=offset)


@router.put("", response_model=Page[OutlineNode])
async def replace_outline(
    project_id: uuid.UUID,
    body: list[OutlineTreeReplaceNode],
    response: Response,
    if_match: str | None = Header(default=None),
    service: OutlineService = Depends(get_outline_service),
    access: ProjectAccess = Depends(project_rule(Capability.edit)),
) -> Page[OutlineNode]:
    tree = [entry.model_dump(exclude_unset=True) for entry in body]
    nodes, version = await service.replace(project_id, tree, expected_version=_expected_version(if_match))
    response.headers["ETag"] = _etag(version)
    items = [to_schema(node) for node in nodes]
    # This response returns the whole (just-replaced) outline in one shot,
    # not a real page of it - `limit` echoing `len(items)` used to fall to 0
    # for an empty outline even though `PageParams.limit`'s documented
    # minimum everywhere else is 1 (issue #61).
    return Page[OutlineNode](items=items, total=len(items), limit=max(len(items), 1), offset=0)


@router.post("", response_model=OutlineNode, status_code=status.HTTP_201_CREATED)
async def create_outline_node(
    project_id: uuid.UUID,
    body: OutlineNodeCreate,
    response: Response,
    service: OutlineService = Depends(get_outline_service),
    access: ProjectAccess = Depends(project_rule(Capability.edit)),
) -> OutlineNode:
    node = await service.create(
        project_id,
        node_id=body.id,
        parent_id=body.parent_id,
        title=body.title,
        order_index=body.order_index,
        summary=body.summary,
        target_pages=body.target_pages,
        sub_prompt=body.sub_prompt,
        math_level=body.math_level,
        equation_density_level=body.equation_density_level,
    )
    response.headers["ETag"] = await _current_etag(service, project_id)
    return to_schema(node)


@router.post("/parse", response_model=OutlineDraft)
async def parse_outline(
    project_id: uuid.UUID,
    body: OutlineParseRequest,
    response: Response,
    service: OutlineImportService = Depends(get_outline_import_service),
    access: ProjectAccess = Depends(project_rule(Capability.edit)),
    access_service: AccessService = Depends(get_access_service),
) -> OutlineDraft:
    """Preview pasted text or an uploaded file (one of the caller's own
    uploads) as an outline draft diffed against the current outline (issue
    #185). Writes nothing."""
    if body.file_id is not None:
        await access_service.require_own_upload(
            access.user, body.file_id, not_found=f"file {body.file_id} not found"
        )
    draft = await service.preview(project_id, text=body.text, file_id=body.file_id)
    # The version the draft was diffed against: `If-Match` when applying it.
    response.headers["ETag"] = _etag(draft.version)
    return OutlineDraft(
        nodes=[draft_to_schema(node) for node in draft.nodes],
        warnings=draft.warnings,  # type: ignore[arg-type]
    )


@router.post("/proposals", response_model=Run, status_code=status.HTTP_202_ACCEPTED)
async def propose_outline(
    project_id: uuid.UUID,
    body: OutlineProposalRequest,
    runs: RunService = Depends(get_run_service),
    access: ProjectAccess = Depends(project_rule(Capability.run)),
) -> Run:
    """Queue an outline proposal (issue #185): a `plan` run - chapters from
    the topic, the author's draft and what the sources cover, then each
    chapter's sections; or, with `nodeId`, that node's sections. Replaces the
    project's unfinished proposal; 409 while another run is active. Cancel it
    with `POST /runs/{runId}/cancel`."""
    run = await runs.propose(
        project_id,
        node_id=body.node_id,
        hint=body.hint,
        instruction=body.instruction,
        started_by=access.user.id,
    )
    return await run_to_schema(run, queue_position=await runs.queue_position(run))


@router.get("/proposals/{run_id}", response_model=OutlineProposal)
async def get_outline_proposal(
    project_id: uuid.UUID,
    run_id: uuid.UUID,
    response: Response,
    runs: RunService = Depends(get_run_service),
    service: OutlineImportService = Depends(get_outline_import_service),
    access: ProjectAccess = Depends(project_rule(Capability.read)),
) -> OutlineProposal:
    """The proposal so far as a draft diffed against the current outline;
    `ETag` is the outline version it was diffed against (`If-Match` when
    applying it)."""
    proposal = await service.proposal(project_id, await runs.get(run_id))
    response.headers["ETag"] = _etag(proposal.version)
    return OutlineProposal(
        status=proposal.status,
        error=proposal.error,
        nodes=[draft_to_schema(node) for node in proposal.nodes],
    )


@router.post("/fit-budget", response_model=Page[OutlineNode])
async def fit_outline_budget(
    project_id: uuid.UUID,
    service: OutlineService = Depends(get_outline_service),
    access: ProjectAccess = Depends(project_rule(Capability.edit)),
) -> Page[OutlineNode]:
    """Rescale every page budget to the project's `totalPagesBudget`
    (issue #185). Returns the whole outline."""
    nodes = await service.fit_budget(project_id)
    items = [to_schema(node) for node in nodes]
    return Page[OutlineNode](items=items, total=len(items), limit=max(len(items), 1), offset=0)


@router.post("/unlock-all", response_model=Page[OutlineNode])
async def unlock_all_outline_nodes(
    project_id: uuid.UUID,
    service: OutlineService = Depends(get_outline_service),
    access: ProjectAccess = Depends(project_rule(Capability.edit)),
) -> Page[OutlineNode]:
    """Clear `contentLocked` on every node of the project (issue #113) so
    the next full run regenerates everything. Idempotent. Returns the
    whole outline, like `PUT /outline` does."""
    nodes = await service.unlock_all(project_id)
    items = [to_schema(node) for node in nodes]
    return Page[OutlineNode](items=items, total=len(items), limit=max(len(items), 1), offset=0)


@router.get("/{node_id}", response_model=OutlineNode)
async def get_outline_node(
    project_id: uuid.UUID,
    node_id: uuid.UUID,
    service: OutlineService = Depends(get_outline_service),
    access: ProjectAccess = Depends(project_rule(Capability.read)),
) -> OutlineNode:
    node = await service.get(project_id, node_id)
    return with_hash(to_schema(node), node)


@router.post("/{node_id}/compare", response_model=SectionCompare)
async def compare_section_text(
    project_id: uuid.UUID,
    node_id: uuid.UUID,
    body: SectionCompareRequest,
    service: OutlineService = Depends(get_outline_service),
    access: ProjectAccess = Depends(project_rule(Capability.read)),
) -> SectionCompare:
    """What saving `text` over the section's stored text would change (issue
    #364): the stored text, its hash and the word-level edits from it to `text`. Writes nothing - the editor shows it when its save was
    refused with `content_conflict`."""
    content, hunks = await service.compare(project_id, node_id, body.text)
    return SectionCompare(
        content=content,
        content_hash=content_hash(content),
        hunks=[TextHunk(**hunk.to_dict()) for hunk in hunks],
    )


def _version_schema(entry: HistoryEntry) -> dict:
    return dict(
        id=entry.id,
        kind=entry.kind,
        author_id=entry.author_id,
        author_name=entry.author_name,
        run_id=entry.run_id,
        round=entry.round,
        restored_from=entry.restored_from,
        created_at=entry.created_at,
        updated_at=entry.updated_at,
        words=len(entry.content_markdown.split()),
        content_hash=entry.content_hash,
        current=entry.current,
    )


@router.get("/{node_id}/versions", response_model=SectionVersions)
async def list_section_versions(
    project_id: uuid.UUID,
    node_id: uuid.UUID,
    service: OutlineService = Depends(get_outline_service),
    access: ProjectAccess = Depends(project_rule(Capability.read)),
) -> SectionVersions:
    """The section's earlier texts, newest first (issue #364): what runs wrote
    (with the draft and review rounds of each run), what people saved (one entry
    per editing session), accepted suggestions and restores, with who and when.
    Texts are left out; `GET .../versions/{versionId}` has one."""
    entries = await service.history(project_id, node_id)
    return SectionVersions(items=[SectionVersion(**_version_schema(e)) for e in entries])


@router.get("/{node_id}/versions/{version_id}", response_model=SectionVersionDetail)
async def get_section_version(
    project_id: uuid.UUID,
    node_id: uuid.UUID,
    version_id: str,
    service: OutlineService = Depends(get_outline_service),
    access: ProjectAccess = Depends(project_rule(Capability.read)),
) -> SectionVersionDetail:
    entry = await service.history_entry(project_id, node_id, version_id)
    return SectionVersionDetail(**_version_schema(entry), content_markdown=entry.content_markdown)


@router.post("/{node_id}/versions/{version_id}/restore", response_model=OutlineNode)
async def restore_section_version(
    project_id: uuid.UUID,
    node_id: uuid.UUID,
    version_id: str,
    body: SectionRestoreRequest,
    service: OutlineService = Depends(get_outline_service),
    access: ProjectAccess = Depends(project_rule(Capability.edit)),
) -> OutlineNode:
    """Make an earlier text the section's text again: a save like any other (the
    same `expectedContentHash` precondition, `node_generating`/`run_active`
    refusals and content-lock rules), recorded as a new `restore` entry; nothing
    in the history is removed."""
    node = await service.restore(
        project_id,
        node_id,
        version_id,
        expected_hash=body.expected_content_hash,
        author_id=access.user.id,
    )
    return with_hash(to_schema(node), node)


@router.get("/{node_id}/citation-evidence", response_model=SectionCitationEvidence)
async def get_citation_evidence(
    project_id: uuid.UUID,
    node_id: uuid.UUID,
    service: OutlineService = Depends(get_outline_service),
    access: ProjectAccess = Depends(project_rule(Capability.read)),
) -> SectionCitationEvidence:
    """What stands behind each citation the last run imported for the section
    (issue #367): per key the excerpt the engine read for it and the citation
    check's verdict per citation. Reading: every member may."""
    rows = await service.citation_evidence(project_id, node_id)
    return SectionCitationEvidence(citations=[CitationEvidence.model_validate(row) for row in rows])


@router.patch("/{node_id}", response_model=OutlineNode)
async def update_outline_node(
    project_id: uuid.UUID,
    node_id: uuid.UUID,
    body: OutlineNodeUpdate,
    response: Response,
    service: OutlineService = Depends(get_outline_service),
    access: ProjectAccess = Depends(project_rule(Capability.edit)),
) -> OutlineNode:
    changes = body.model_dump(exclude_unset=True)
    node = await service.update(project_id, node_id, changes, author_id=access.user.id)
    response.headers["ETag"] = await _current_etag(service, project_id)
    return with_hash(to_schema(node), node)


@router.delete("/{node_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_outline_node(
    project_id: uuid.UUID,
    node_id: uuid.UUID,
    service: OutlineService = Depends(get_outline_service),
    access: ProjectAccess = Depends(project_rule(Capability.edit)),
) -> Response:
    await service.delete(project_id, node_id)
    return Response(
        status_code=status.HTTP_204_NO_CONTENT,
        headers={"ETag": await _current_etag(service, project_id)},
    )
