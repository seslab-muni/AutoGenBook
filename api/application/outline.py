from __future__ import annotations

import uuid
from collections import Counter
from dataclasses import replace as dataclass_replace
from datetime import datetime, timezone
from typing import Any, Sequence

from starlette.concurrency import run_in_threadpool

from api.application.reanchor import reanchor_node_cards
from api.application.section_history import HistoryEntry, history_entries, history_entry, record_text
from api.application.revision_apply import content_hash
from api.core.errors import Conflict, NotFound, ValidationFailed
from engine.outline import DraftNode, distribute, fit, place_new_node
from engine.util.textdiff import Hunk, diff_hunks
from api.domain.models import (
    MathLevel,
    NodeStatus,
    OutlineNode,
    Project,
    RunKind,
    SourceScope,
    VersionKind,
)
from api.domain.outline import (
    OutlineTree,
    assign_positions,
    build_tree,
    outline_order,
    depth_of,
    subtree_ids,
    word_budget_for,
)
from api.domain.ports import (
    OutlineRepository,
    CommentRepository,
    ProjectRepository,
    RunRepository,
    SourceRepository,
)


# Largest outline `replace` accepts (the import draft is capped lower, at
# `engine.outline.MAX_NODES`); bounds the work one request can cause.
MAX_OUTLINE_NODES = 2000


def _preorder(nodes: list[DraftNode]) -> list[DraftNode]:
    out: list[DraftNode] = []
    for node in nodes:
        out.append(node)
        out.extend(_preorder(node.children))
    return out


def _resize_subtrees(
    flat: Sequence[OutlineNode], nodes: Sequence[OutlineNode], pages: Sequence[float]
) -> list[OutlineNode]:
    """`nodes` with their new page budgets, and every descendant rescaled in
    proportion (`engine.outline.fit`) so each subtree still adds up."""
    now = datetime.now(timezone.utc)
    by_parent: dict[uuid.UUID | None, list[OutlineNode]] = {}
    for node in flat:
        by_parent.setdefault(node.parent_id, []).append(node)
    for siblings in by_parent.values():
        siblings.sort(key=lambda n: n.order_index)
    changed: list[OutlineNode] = []

    def resize(node: OutlineNode, new_pages: float) -> None:
        if new_pages != node.target_pages:
            changed.append(
                dataclass_replace(node, target_pages=new_pages, word_budget=word_budget_for(new_pages), updated_at=now)
            )
        children = by_parent.get(node.id, [])
        if children:
            drafts = fit([DraftNode(title=c.title, n_pages=c.target_pages) for c in children], new_pages)
            for child, draft in zip(children, drafts):
                resize(child, float(draft.n_pages or child.target_pages))

    for node, new_pages in zip(nodes, pages):
        resize(node, float(new_pages))
    return changed


def _word_count(markdown: str) -> int:
    return len(markdown.split())


def _subtree_height(node_id: uuid.UUID, flat: Sequence[OutlineNode]) -> int:
    """Number of levels spanned by `node_id`'s subtree (1 for a leaf)."""
    ids = subtree_ids(node_id, flat)
    own_depth = depth_of(node_id, flat)
    return max(depth_of(node_id_, flat) for node_id_ in ids) - own_depth + 1


class OutlineService:
    def __init__(
        self,
        outline_repository: OutlineRepository,
        project_repository: ProjectRepository,
        run_repository: RunRepository,
        source_repository: SourceRepository | None = None,
        comment_repository: CommentRepository | None = None,
    ) -> None:
        self._comment_repository = comment_repository
        self._outline_repository = outline_repository
        self._project_repository = project_repository
        self._run_repository = run_repository
        self._source_repository = source_repository

    async def _normalize_source_scope(
        self, project_id: uuid.UUID, node: OutlineNode, changes: dict[str, Any]
    ) -> None:
        """Validate/normalize a `source_scope`/`source_ids` change in place
        (issue #138): ids are de-duplicated (order kept) and must name live
        sources of this project; `selected` needs at least one; any other
        scope stores no ids."""
        if "source_scope" not in changes and "source_ids" not in changes:
            return
        scope = changes.get("source_scope", node.source_scope)
        if scope is None:
            raise ValidationFailed("sourceScope cannot be null")
        scope = SourceScope(scope)
        ids = changes.get("source_ids")
        if ids is None:
            ids = node.source_ids if "source_scope" not in changes else []
        if "source_scope" not in changes and ids:
            # Sending only `sourceIds` means "restrict to these".
            scope = SourceScope.SELECTED
        ids = list(dict.fromkeys(ids))

        if scope != SourceScope.SELECTED:
            if ids:
                raise ValidationFailed(
                    f"sourceIds must be empty unless sourceScope is 'selected' (got {scope.value!r})"
                )
        else:
            if not ids:
                raise ValidationFailed("sourceScope 'selected' requires at least one sourceId")
            if self._source_repository is None:  # pragma: no cover - wiring error
                raise RuntimeError("OutlineService needs a source repository to validate sourceIds")
            live = {source.id for source in await self._source_repository.list_all(project_id)}
            unknown = [str(source_id) for source_id in ids if source_id not in live]
            if unknown:
                raise ValidationFailed(
                    f"sourceIds not attached to project {project_id}: {', '.join(unknown)}"
                )
        changes["source_scope"] = scope
        changes["source_ids"] = ids

    @staticmethod
    def _reject_if_content_locked_parent(parent: OutlineNode) -> None:
        """A content lock only means something on a leaf (issue #113): the
        CLI writes section files for leaves only, and `StructureBuilder`
        emits no lock for a node with children - so a child added or moved
        under a locked leaf would silently drop its kept text from the book
        while the UI still counts it as locked. Refuse instead."""
        if parent.content_locked:
            raise Conflict(
                f"outline node {parent.id} is content-locked; unlock it before adding "
                "sections under it"
            )

    @staticmethod
    def _normalize_content_lock(
        node: OutlineNode, flat: Sequence[OutlineNode], changes: dict[str, Any]
    ) -> None:
        """Validate a `content_locked` change in place (issue #113). A lock
        only makes sense on a leaf that already has text: the CLI only ever
        writes `sections/<key>.md` for leaves, and there is nothing to keep
        on a blank node. A `content_markdown` write that blanks a currently
        locked node clears the lock in the same write instead of 422-ing -
        that write is typically the editor's debounced autosave, and a
        validation toast mid-typing would be confusing."""
        if "content_locked" in changes and changes["content_locked"] is None:
            # An explicit `null` means "leave it alone", never "write NULL".
            changes.pop("content_locked")
        if "content_locked" not in changes and "content_markdown" not in changes:
            return
        content = changes.get("content_markdown", node.content_markdown) or ""
        wants_lock = changes.get("content_locked", node.content_locked)
        if not wants_lock:
            return
        if not content.strip():
            if "content_locked" in changes:
                raise ValidationFailed(
                    "contentLocked requires the node to have content; write the section first"
                )
            changes["content_locked"] = False
            return
        if "content_locked" in changes and any(other.parent_id == node.id for other in flat):
            raise Conflict(
                f"outline node {node.id} has child sections; only a leaf's content can be locked"
            )

    async def _with_counts(
        self, project_id: uuid.UUID, nodes: Sequence[OutlineNode]
    ) -> list[OutlineNode]:
        """Fill the badge counts (open comments and pending suggestions,
        issue #182; open review issues by severity, #310) from one grouped
        `node_comments` query for the whole project."""
        if self._comment_repository is None:
            return list(nodes)
        counts = await self._comment_repository.counts_for_project(project_id)
        if not counts:
            return list(nodes)
        return [
            dataclass_replace(
                node,
                open_comment_count=counts[node.id].open_comments,
                pending_suggestion_count=counts[node.id].pending_suggestions,
                open_major_issue_count=counts[node.id].open_major_issues,
                open_minor_issue_count=counts[node.id].open_minor_issues,
            )
            if node.id in counts
            else node
            for node in nodes
        ]

    async def _get_project(self, project_id: uuid.UUID) -> Project:
        project = await self._project_repository.get(project_id)
        if project is None:
            raise NotFound(f"project {project_id} does not exist")
        return project

    async def _reject_if_run_active(self, project_id: uuid.UUID) -> None:
        """A `full`/`regenerate_section` run reads the outline once, up
        front, into its work directory (`GenerationService._prepare_work_dir`
        / `_prepare_regenerate`) and matches its own results back onto outline
        rows by *recomputed* `cli_key` once it finishes (`graph_import.py`).
        A structural edit landing in between (insert/delete/move, which
        shifts every sibling's recomputed key) makes that recompute-at-import
        match the wrong rows - see issue #74: a probe reproduced generated
        content and titles landing on the wrong node, silently discarding a
        real section. Block the write instead of racing it."""
        active = await self._run_repository.list_active_for_project(project_id)
        # A `plan` run (issue #185) only reads the outline and writes nothing back.
        if any(run.kind != RunKind.plan for run in active):
            raise Conflict(
                f"project {project_id} has an active run; the outline's structure "
                "can't be changed until it finishes or is cancelled"
            )

    async def _guard_text_write(
        self, node: OutlineNode, changes: dict[str, Any], expected_hash: str | None
    ) -> None:
        """Refuse a write of the section's text that would replace text its
        author has not seen, or that a run is about to replace (issue #364):

        - `expected_hash` (the `contentHash` of the text the edit was based on)
          differs from the stored text: someone else changed it - 409
          `content_conflict`;
        - a regenerate run is writing this section (`drafting`) - 409
          `node_generating`;
        - a full run is queued or running and the section is not content-locked:
          its import replaces every unlocked leaf, so the edit would be lost
          without a trace - 409 `run_active` (lock the section to keep editing it).

        The same rules `RevisionService.accept` applies to an accepted
        suggestion. The hash is checked on every text write; the run rules only
        when the text changes (a write that leaves it as it is replaces nothing).
        The hash is of the field written (`contentMarkdown`, else a LaTeX-only
        section's `contentLatex`)."""
        field = "content_markdown" if "content_markdown" in changes else "content_latex"
        current = getattr(node, field) or ""
        if expected_hash is not None and expected_hash != content_hash(current):
            raise Conflict(
                "the section changed since you loaded it (an accepted suggestion, a run "
                "or another editor); compare it with your text before saving",
                code="content_conflict",
                extensions={"currentContentHash": content_hash(current)},
            )
        if (changes[field] or "") == current:
            return
        active = await self._run_repository.list_active_for_project(node.project_id)
        regenerating = any(
            run.kind == RunKind.regenerate_section and run.target_node_id == node.id
            for run in active
        )
        if node.status == NodeStatus.DRAFTING or regenerating:
            raise Conflict(
                "this section is being generated by a run; its text would be overwritten",
                code="node_generating",
            )
        locks = node.content_locked or changes.get("content_locked") is True
        if not locks and any(run.kind == RunKind.full for run in active):
            raise Conflict(
                "a full run is active and would overwrite this section; edit it after the "
                "run finishes (or lock the section's content first)",
                code="run_active",
            )

    async def _reject_unlock_during_full_run(self, project_id: uuid.UUID) -> None:
        """A full run's import reads each section's lock when it finishes: a
        section unlocked meanwhile would have the run's text (for a section
        locked at the start, its verbatim copy of the old text) written over
        whatever was edited while it was locked. So no lock is lifted while a
        full run is queued or running (issue #364) - neither one by one, nor
        by a text write that blanks a locked section, nor all at once."""
        active = await self._run_repository.list_active_for_project(project_id)
        if any(run.kind == RunKind.full for run in active):
            raise Conflict(
                "a full run is active; a content lock cannot be lifted until it finishes or is "
                "cancelled",
                code="run_active",
            )

    def _get_node(
        self, project_id: uuid.UUID, node_id: uuid.UUID, flat: Sequence[OutlineNode]
    ) -> OutlineNode:
        for node in flat:
            if node.id == node_id and node.project_id == project_id:
                return node
        raise NotFound(f"outline node {node_id} does not exist")

    async def project(self, project_id: uuid.UUID) -> Project:
        """The project, or 404 - its `outline_version` is the outline's ETag."""
        return await self._get_project(project_id)

    async def list(
        self, project_id: uuid.UUID, *, format: str = "flat"
    ) -> tuple[list[OutlineNode] | list[OutlineTree], int]:
        await self._get_project(project_id)
        flat = await self._with_counts(
            project_id, await self._outline_repository.list(project_id)
        )
        positioned = outline_order(flat)  # the book's order (1.1, 1.2, 2.1), so a page or a search reads in it
        if format == "tree":
            return build_tree(flat), len(positioned)
        return positioned, len(positioned)

    async def get(self, project_id: uuid.UUID, node_id: uuid.UUID) -> OutlineNode:
        await self._get_project(project_id)
        flat = await self._with_counts(
            project_id, await self._outline_repository.list(project_id)
        )
        node = self._get_node(project_id, node_id, flat)
        positioned = {n.id: n for n in assign_positions(flat)}
        return positioned[node.id]

    async def citation_evidence(self, project_id: uuid.UUID, node_id: uuid.UUID) -> list[dict]:
        """The node's stored citation rows with what stands behind them (issue
        #367): one row read, not the positioned outline `get` builds."""
        await self._get_project(project_id)
        node = await self._outline_repository.get(node_id)
        if node is None or node.project_id != project_id:
            raise NotFound(f"outline node {node_id} does not exist")
        return [row for row in node.rag_citations if isinstance(row, dict)]

    async def compare(
        self, project_id: uuid.UUID, node_id: uuid.UUID, text: str
    ) -> tuple[str, list[Hunk]]:
        """The section's stored text - its Markdown, or a LaTeX-only section's
        LaTeX (what the editor edits) - and the word-level edits that turn it
        into `text` (issue #364): what saving `text` over it would change.
        Diffed off the event loop: a large section with many repeated words
        may take the diff's whole time budget."""
        node = await self.get(project_id, node_id)
        content = node.content_markdown or ""
        if not content and node.content_latex:
            content = node.content_latex
        return content, await run_in_threadpool(diff_hunks, content, text)

    async def history(self, project_id: uuid.UUID, node_id: uuid.UUID) -> list[HistoryEntry]:
        """The section's earlier texts, newest first (`section_history`)."""
        return await history_entries(self._outline_repository, await self.get(project_id, node_id))

    async def history_entry(
        self, project_id: uuid.UUID, node_id: uuid.UUID, entry_id: str
    ) -> HistoryEntry:
        entry = await history_entry(
            self._outline_repository, await self.get(project_id, node_id), entry_id
        )
        if entry is None:
            raise NotFound(f"version {entry_id} of outline node {node_id} does not exist")
        return entry

    async def restore(
        self,
        project_id: uuid.UUID,
        node_id: uuid.UUID,
        entry_id: str,
        *,
        expected_hash: str,
        author_id: uuid.UUID | None,
    ) -> OutlineNode:
        """Make an earlier text the section's text again (issue #364): an
        ordinary text write - the same hash precondition, run guards and content
        lock rules as a save - recorded as a new `restore` version; nothing in
        the history is removed."""
        entry = await self.history_entry(project_id, node_id, entry_id)
        changes: dict[str, Any] = {
            "content_markdown": entry.content_markdown,
            "expected_content_hash": expected_hash,
        }
        return await self.update(
            project_id,
            node_id,
            changes,
            author_id=author_id,
            version_kind=VersionKind.RESTORE,
            restored_from=entry.id,
        )

    async def create(
        self,
        project_id: uuid.UUID,
        *,
        parent_id: uuid.UUID | None,
        title: str,
        node_id: uuid.UUID | None = None,
        order_index: int | None = None,
        summary: str = "",
        target_pages: float | None = None,
        sub_prompt: str | None = None,
        math_level: MathLevel = MathLevel.RIGOROUS,
        equation_density_level: int | None = None,
    ) -> OutlineNode:
        project = await self._get_project(project_id)
        await self._reject_if_run_active(project_id)
        flat = await self._outline_repository.list(project_id)
        by_id = {n.id: n for n in flat}
        if node_id is not None and await self._outline_repository.id_in_use(node_id):
            raise Conflict(f"outline node id {node_id} is already in use")

        if parent_id is not None:
            parent = by_id.get(parent_id)
            if parent is None or parent.project_id != project_id:
                raise NotFound(f"parent node {parent_id} does not exist")
            self._reject_if_content_locked_parent(parent)
            depth = depth_of(parent_id, flat) + 1
        else:
            depth = 1
        if depth > project.max_outline_levels:
            raise ValidationFailed(
                f"depth {depth} would exceed project.maxOutlineLevels="
                f"{project.max_outline_levels}"
            )

        siblings = [n for n in flat if n.parent_id == parent_id]
        # An explicit `order_index` is inserted, not trusted verbatim
        # (issue #67): naively writing the caller's value raised a generic
        # 500 on a real collision under a non-root parent (a raw
        # `IntegrityError` from `uq_outline_nodes_project_parent_order`),
        # and silently produced two nodes sharing the same root-level
        # position (`parent_id IS NULL`, which Postgres's default unique-
        # index semantics never compare equal). The requested index is
        # validated against the current sibling count and, below, routed
        # through the same shift-siblings `reorder` call `update` already
        # uses for a position change, instead of being written directly.
        requested_order_index = order_index
        if requested_order_index is not None and not (
            0 <= requested_order_index <= len(siblings)
        ):
            raise ValidationFailed(
                f"orderIndex {requested_order_index} is out of range for parent "
                f"{parent_id}; must be between 0 and {len(siblings)}"
            )
        # Placeholder position for the initial insert - guaranteed free
        # since it's past every existing sibling's index; `reorder` below
        # overwrites every sibling's (including this new node's) final
        # `order_index` in one pass, so this value never actually surfaces.
        order_index = max((n.order_index for n in siblings), default=-1) + 1

        resized: list[OutlineNode] = []
        if target_pages is None:
            # Issue #185: a new node takes what its parent's budget (the book's
            # at the top) leaves, or an equal share with its siblings shrinking
            # to make room, so adding sections one by one keeps the outline
            # adding up (`engine.outline.place_new_node`).
            ordered = sorted(siblings, key=lambda n: n.order_index)
            parent_node = by_id.get(parent_id) if parent_id is not None else None
            target_pages, sibling_pages = place_new_node(
                parent_node.target_pages if parent_node else float(project.total_pages_budget),
                [n.target_pages for n in ordered],
            )
            if sibling_pages is not None:
                resized = _resize_subtrees(flat, ordered, sibling_pages)
        resolved_target_pages = target_pages
        resolved_equation_density = (
            equation_density_level
            if equation_density_level is not None
            else project.equation_frequency_level
        )

        now = datetime.now(timezone.utc)
        node = OutlineNode(
            id=node_id or uuid.uuid4(),
            project_id=project_id,
            parent_id=parent_id,
            order_index=order_index,
            title=title,
            summary=summary,
            status=NodeStatus.NOT_STARTED,
            target_pages=resolved_target_pages,
            word_budget=word_budget_for(resolved_target_pages),
            actual_words=0,
            equation_density_level=resolved_equation_density,
            math_level=math_level,
            sub_prompt=sub_prompt,
            content_markdown="",
            content_latex="",
            rag_citations=[],
            reviewer_score=None,
            reviewer_notes=None,
            created_at=now,
            updated_at=now,
        )
        if resized:
            # The project row first (the lock order of every structural write),
            # then the siblings' budgets, committed together with the insert.
            await self._outline_repository.bump_version(project_id)
            for sibling in resized:
                await self._outline_repository.update(
                    sibling, fields=("target_pages", "word_budget"), commit=False
                )
        created = await self._outline_repository.add(node)

        if requested_order_index is not None:
            sibling_ids = [n.id for n in siblings]
            new_order = (
                sibling_ids[:requested_order_index]
                + [created.id]
                + sibling_ids[requested_order_index:]
            )
            await self._outline_repository.reorder(project_id, parent_id, new_order)
            refreshed = await self._outline_repository.list(project_id)
            positioned = {
                n.id: n
                for n in assign_positions(await self._with_counts(project_id, refreshed))
            }
            return positioned[created.id]

        positioned = {
            n.id: n
            for n in assign_positions(await self._with_counts(project_id, flat + [created]))
        }
        return positioned[created.id]

    async def update(
        self,
        project_id: uuid.UUID,
        node_id: uuid.UUID,
        changes: dict[str, Any],
        *,
        author_id: uuid.UUID | None = None,
        version_kind: VersionKind = VersionKind.EDIT,
        restored_from: str | None = None,
    ) -> OutlineNode:
        """A partial update. A change of `content_markdown` is recorded in the
        section's history (`section_history.record_text`) as `version_kind`
        by `author_id`, in the same transaction."""
        project = await self._get_project(project_id)
        changes = dict(changes)
        expected_hash = changes.pop("expected_content_hash", None)
        edit_session = changes.pop("edit_session", None)
        if "content_markdown" in changes or "content_latex" in changes:
            # A text write takes the node row lock first (the same order as
            # `RevisionService.accept`), so it cannot interleave with an accept
            # that is rewriting the same text; the lock is held to the commit.
            locked = await self._outline_repository.get_for_update(node_id)
            if locked is None or locked.project_id != project_id:
                raise NotFound(f"outline node {node_id} does not exist")
            try:
                await self._guard_text_write(locked, changes, expected_hash)
            except Conflict:
                await self._outline_repository.rollback()
                raise
        flat = await self._outline_repository.list(project_id)
        node = self._get_node(project_id, node_id, flat)

        await self._normalize_source_scope(project_id, node, changes)
        if "content_markdown" in changes:
            changes["actual_words"] = _word_count(changes["content_markdown"] or "")
        self._normalize_content_lock(node, flat, changes)
        if node.content_locked and changes.get("content_locked") is False:
            try:
                await self._reject_unlock_during_full_run(project_id)
            except Conflict:
                await self._outline_repository.rollback()
                raise
        if "target_pages" in changes and "word_budget" not in changes:
            # Keep `word_budget` in sync with `target_pages` unless the
            # caller explicitly set both in this same request - `word_budget`
            # was previously only derived at node-creation time and left
            # stale by every later `target_pages` edit (issue #68).
            changes["word_budget"] = word_budget_for(changes["target_pages"])

        old_parent_id = node.parent_id
        parent_changed = "parent_id" in changes and changes["parent_id"] != old_parent_id
        new_parent_id = changes.pop("parent_id", old_parent_id)
        requested_order_index = changes.pop("order_index", None)
        touches_position = parent_changed or requested_order_index is not None

        if touches_position:
            await self._reject_if_run_active(project_id)
            # The project row first, like every structural writer; the move is
            # then one transaction (no outline version in between sees it half done).
            await self._outline_repository.bump_version(project_id)

        if parent_changed:
            if new_parent_id is not None:
                new_parent = next(
                    (n for n in flat if n.id == new_parent_id and n.project_id == project_id),
                    None,
                )
                if new_parent is None:
                    raise NotFound(f"parent node {new_parent_id} does not exist")
                self._reject_if_content_locked_parent(new_parent)
                if new_parent_id in subtree_ids(node_id, flat):
                    raise ValidationFailed("cannot move a node into its own subtree")
            target_depth = (depth_of(new_parent_id, flat) if new_parent_id else 0) + 1
            height = _subtree_height(node_id, flat)
            if target_depth + height - 1 > project.max_outline_levels:
                raise ValidationFailed(
                    f"moving node {node_id} would exceed project.maxOutlineLevels="
                    f"{project.max_outline_levels}"
                )

        updated = dataclass_replace(
            node, **changes, updated_at=datetime.now(timezone.utc)
        )
        # Write only the columns this request actually changed (plus
        # `updated_at`) rather than the whole row - two concurrent `PATCH
        # /outline/{nodeId}` requests touching different fields (a
        # debounced content autosave racing a `status`
        # toggle) would otherwise each silently revert the other's change
        # with their own stale copy of it (issue #56).
        content_changed = "content_markdown" in changes and (
            changes["content_markdown"] or ""
        ) != (node.content_markdown or "")
        if content_changed:
            # The cards beside the text follow it (issue #182) and the history
            # records it (issue #364), in the same transaction as the write.
            await self._outline_repository.update(
                updated, fields=tuple(changes.keys()), commit=False
            )
            try:
                if self._comment_repository is not None:
                    await reanchor_node_cards(
                        self._comment_repository, node_id, changes["content_markdown"] or ""
                    )
                await record_text(
                    self._outline_repository,
                    node,
                    changes["content_markdown"] or "",
                    kind=version_kind,
                    author_id=author_id,
                    restored_from=restored_from,
                    edit_session=edit_session,
                    now=updated.updated_at,
                )
            except BaseException:
                await self._outline_repository.rollback()
                raise
            await self._outline_repository.commit()
        else:
            await self._outline_repository.update(
                updated, fields=tuple(changes.keys()), commit=not touches_position
            )

        if touches_position:
            if parent_changed:
                old_siblings = [
                    n.id for n in flat if n.parent_id == old_parent_id and n.id != node_id
                ]
                if old_siblings:
                    await self._outline_repository.reorder(
                        project_id, old_parent_id, old_siblings, commit=False
                    )
            new_siblings = [
                n.id for n in flat if n.parent_id == new_parent_id and n.id != node_id
            ]
            if requested_order_index is None:
                new_order = new_siblings + [node_id]
            else:
                index = max(0, min(requested_order_index, len(new_siblings)))
                new_order = new_siblings[:index] + [node_id] + new_siblings[index:]
            await self._outline_repository.reorder(project_id, new_parent_id, new_order)

        refreshed = await self._outline_repository.list(project_id)
        positioned = {
            n.id: n for n in assign_positions(await self._with_counts(project_id, refreshed))
        }
        return positioned[node_id]

    async def delete(self, project_id: uuid.UUID, node_id: uuid.UUID) -> None:
        """Soft-delete `node_id` and its whole subtree - `OutlineRepository.
        delete_subtree` sets `deleted_at` rather than issuing a SQL `DELETE`,
        so the rows still exist afterwards. The descendant set is recomputed
        by the repository itself at delete time (not from this `flat`
        snapshot) so a child inserted after this read still gets swept up -
        see `SqlAlchemyOutlineRepository.delete_subtree` (issue #75)."""
        await self._get_project(project_id)
        await self._reject_if_run_active(project_id)
        flat = await self._outline_repository.list(project_id)
        self._get_node(project_id, node_id, flat)
        await self._outline_repository.delete_subtree(project_id, node_id)

    async def replace(
        self,
        project_id: uuid.UUID,
        tree: list[dict[str, Any]],
        *,
        expected_version: int | None = None,
    ) -> tuple[list[OutlineNode], int]:
        """Make `tree` the whole outline (issue #185); returns it with the
        new outline version (the `ETag` the write produced). An entry with an `id`
        of this project's node - live, or soft-deleted (an undo) - keeps
        that node: its content, comments, locks and scope, plus every field
        the entry leaves out; an entry without one is a new node; every live
        node not in the tree is soft-deleted. Entries carry only the fields
        the client set (`model_dump(exclude_unset=True)`).

        Page budgets the tree does not state (a new node without
        `targetPages`, or an explicit null) are filled from the project's
        budget by `engine.outline.distribute`: what the stated budgets leave
        is shared by leaf count, so a pasted outline gets a book-sized budget
        instead of one page per node. `expected_version` is the `If-Match`
        precondition (412 when the outline changed since)."""
        project = await self._get_project(project_id)
        await self._reject_if_run_active(project_id)

        requested: list[uuid.UUID] = []
        size = 0
        stack = list(tree)
        while stack:  # iterative: the body's depth is validated only below
            entry = stack.pop()
            size += 1
            if size > MAX_OUTLINE_NODES:
                raise ValidationFailed(f"an outline has at most {MAX_OUTLINE_NODES} nodes")
            if entry.get("id") is not None:
                requested.append(entry["id"])
            stack.extend(entry.get("children") or [])
        duplicates = sorted(str(i) for i, n in Counter(requested).items() if n > 1)
        if duplicates:
            raise ValidationFailed(f"outline node ids appear more than once: {', '.join(duplicates)}")
        known = {
            node.id: node
            for node in await self._outline_repository.get_many_including_deleted(project_id, requested)
        }
        unknown = [str(i) for i in requested if i not in known]
        if unknown:
            raise ValidationFailed(f"outline node ids not in project {project_id}: {', '.join(unknown)}")

        now = datetime.now(timezone.utc)
        flat_nodes: list[OutlineNode] = []
        kept_fields: dict[uuid.UUID, tuple[str, ...]] = {}
        drafts: list[DraftNode] = []
        unstated: list[bool] = []  # parallel to `flat_nodes`: budget to fill

        def walk(
            entries: list[dict[str, Any]], parent_id: uuid.UUID | None, depth: int, siblings: list[DraftNode]
        ) -> None:
            if entries and depth > project.max_outline_levels:
                raise ValidationFailed(
                    f"outline depth {depth} would exceed project.maxOutlineLevels="
                    f"{project.max_outline_levels}"
                )
            for index, entry in enumerate(entries):
                children = entry.get("children") or []
                base = known.get(entry.get("id")) if entry.get("id") is not None else None
                pages = entry.get("target_pages") if "target_pages" in entry else (base.target_pages if base else None)
                if base is not None:
                    if base.content_locked and children:
                        self._reject_if_content_locked_parent(base)
                    changes = {
                        key: entry[key]
                        for key in ("title", "summary", "sub_prompt", "math_level", "equation_density_level")
                        if key in entry
                    }
                    if changes.get("summary") is None:
                        changes.pop("summary", None)
                    if "math_level" in changes and changes["math_level"] is None:
                        changes.pop("math_level")
                    if "equation_density_level" in changes and changes["equation_density_level"] is None:
                        changes["equation_density_level"] = project.equation_frequency_level
                    node = dataclass_replace(
                        base,
                        **changes,
                        parent_id=parent_id,
                        order_index=index,
                        deleted_at=None,
                        updated_at=now,
                    )
                    # Only what this entry sends is written: a kept node's other
                    # fields keep whatever a concurrent edit put there.
                    written = ("parent_id", "order_index", *changes)
                    if "target_pages" in entry:
                        written += ("target_pages", "word_budget")
                    kept_fields[node.id] = written
                else:
                    equation_density = entry.get("equation_density_level")
                    node = OutlineNode(
                        id=uuid.uuid4(),
                        project_id=project_id,
                        parent_id=parent_id,
                        order_index=index,
                        title=entry["title"],
                        summary=entry.get("summary") or "",
                        status=NodeStatus.NOT_STARTED,
                        target_pages=1,
                        word_budget=word_budget_for(1),
                        actual_words=0,
                        equation_density_level=(
                            equation_density if equation_density is not None else project.equation_frequency_level
                        ),
                        math_level=entry.get("math_level") or MathLevel.RIGOROUS,
                        sub_prompt=entry.get("sub_prompt"),
                        content_markdown="",
                        content_latex="",
                        rag_citations=[],
                        reviewer_score=None,
                        reviewer_notes=None,
                                    created_at=now,
                        updated_at=now,
                    )
                draft = DraftNode(title=node.title, n_pages=pages)
                siblings.append(draft)
                flat_nodes.append(node)
                drafts.append(draft)
                unstated.append(pages is None)
                walk(children, node.id, depth + 1, draft.children)

        forest: list[DraftNode] = []
        walk(tree, None, 1, forest)
        filled = _preorder(distribute(forest, float(project.total_pages_budget)))
        for index, node in enumerate(flat_nodes):
            pages = filled[index].n_pages if unstated[index] else drafts[index].n_pages
            pages = float(pages if pages is not None else 1)
            if pages != node.target_pages or unstated[index]:
                flat_nodes[index] = dataclass_replace(node, target_pages=pages, word_budget=word_budget_for(pages))
                if node.id in kept_fields and "target_pages" not in kept_fields[node.id]:
                    kept_fields[node.id] += ("target_pages", "word_budget")
        saved, version = await self._outline_repository.replace_all(
            project_id, flat_nodes, expected_version=expected_version, kept_fields=kept_fields
        )
        return assign_positions(await self._with_counts(project_id, saved)), version

    async def fit_budget(self, project_id: uuid.UUID) -> list[OutlineNode]:
        """Rescale every node's page budget so the top level adds up to the
        project's `totalPagesBudget` and each node's children to the node,
        keeping proportions (`engine.outline.fit`). The explicit "fit to
        budget" action; nothing rescales budgets on its own. Not a
        structural write, so allowed while a run is active (the run already
        read its budgets)."""
        project = await self._get_project(project_id)
        flat = assign_positions(await self._outline_repository.list(project_id))
        tree = build_tree(flat)
        order: list[OutlineNode] = []

        def to_draft(entries: list[OutlineTree]) -> list[DraftNode]:
            drafts: list[DraftNode] = []
            for entry in entries:
                order.append(entry.node)
                drafts.append(
                    DraftNode(title=entry.node.title, n_pages=entry.node.target_pages, children=to_draft(entry.children))
                )
            return drafts

        fitted = _preorder(fit(to_draft(tree), float(project.total_pages_budget)))
        now = datetime.now(timezone.utc)
        for node, draft in zip(order, fitted):
            pages = float(draft.n_pages or 1)
            if pages != node.target_pages:
                await self._outline_repository.update(
                    dataclass_replace(node, target_pages=pages, word_budget=word_budget_for(pages), updated_at=now),
                    fields=("target_pages", "word_budget"),
                    commit=False,
                )
        await self._outline_repository.commit()
        return outline_order(
            await self._with_counts(project_id, await self._outline_repository.list(project_id))
        )

    async def duplicate_from(
        self,
        source_project_id: uuid.UUID,
        target_project_id: uuid.UUID,
        *,
        source_id_map: dict[uuid.UUID, uuid.UUID] | None = None,
    ) -> list[OutlineNode]:
        """Deep-copy every outline node of `source_project_id` onto
        `target_project_id` with freshly minted ids, preserving structure -
        used by `ProjectService.duplicate` (issue #4). `source_id_map` maps
        the original project's source ids to their copies so a node's
        `source_ids` (issue #138) keep pointing at the duplicate's own
        sources; ids with no copy are dropped."""
        id_map_sources = source_id_map or {}
        flat = await self._outline_repository.list(source_project_id)
        if not flat:
            return []

        id_map: dict[uuid.UUID, uuid.UUID] = {}
        now = datetime.now(timezone.utc)
        copies: list[OutlineNode] = []
        for node in sorted(flat, key=lambda n: depth_of(n.id, flat)):
            new_id = uuid.uuid4()
            id_map[node.id] = new_id
            copied_source_ids = [
                id_map_sources[sid] for sid in node.source_ids if sid in id_map_sources
            ]
            copied_scope = (
                SourceScope.INHERIT
                if node.source_scope == SourceScope.SELECTED and not copied_source_ids
                else node.source_scope
            )
            copies.append(
                dataclass_replace(
                    node,
                    id=new_id,
                    project_id=target_project_id,
                    parent_id=id_map.get(node.parent_id) if node.parent_id else None,
                    # Not copied from the source node: `cli_key` records what
                    # key a node had in some *specific* past run's
                    # `structure_graph.json` (`graph_import.py`'s docstring),
                    # and the target project has no run of its own yet to
                    # have derived one from (issue #62).
                    cli_key=None,
                    review_summary=None,
                    source_scope=copied_scope,
                    source_ids=copied_source_ids,
                    created_at=now,
                    updated_at=now,
                )
            )
        saved, _version = await self._outline_repository.replace_all(target_project_id, copies)
        return saved

    async def unlock_all(self, project_id: uuid.UUID) -> list[OutlineNode]:
        """Clear `content_locked` on every node of the project in one
        statement (issue #113's "Unlock all") and return the whole outline.
        Idempotent; refused while a full run is queued or running, like a
        single unlock (`_reject_unlock_during_full_run`)."""
        await self._get_project(project_id)
        await self._reject_unlock_during_full_run(project_id)
        await self._outline_repository.clear_content_locked(project_id)
        return assign_positions(
            await self._with_counts(project_id, await self._outline_repository.list(project_id))
        )

    async def count(self, project_id: uuid.UUID) -> int:
        return await self._outline_repository.count(project_id)
