from __future__ import annotations

import uuid
from dataclasses import replace
from typing import TYPE_CHECKING
from datetime import datetime, timezone

from api.application.access import Capability, ProjectAccess
from api.application.comment_anchors import is_resolved, resolve_anchor
from api.application.reanchor import reanchored_status
from api.application.review_import import DISMISSED
from api.application.review_overview import ReviewOverview, build_overview
from api.application.review_rounds import link_cards
from api.core.errors import Conflict, Forbidden, NotFound
from api.domain.models import (
    CommentKind,
    CommentStatus,
    NodeComment,
    OutlineNode,
    ReviewRound,
    User,
)
from api.domain.ports import CommentRepository, OutlineRepository, ProjectRepository

if TYPE_CHECKING:
    from api.application.notifications import Notifier

# Related modules of issue #182:
#  * `api.application.reanchor.reanchor_node_cards` - the single function that
#    re-anchors a node's live cards when its text changes (called from the
#    outline service, the graph import and suggestion accept).
#  * `api.application.review_import` - writes `kind=review` rows (author NULL)
#    from the engine's `section_reviews/<key>.json`.
#  * `api.application.revisions` - the revision service: `kind=suggestion`
#    rows (running -> pending/failed/cancelled -> accepted/rejected), possibly
#    nested in a comment thread (`parent_id`/`thread_id` = the root).

_RESOLVABLE_KINDS = (CommentKind.COMMENT, CommentKind.REVIEW)
_TERMINAL_SUGGESTION = (
    CommentStatus.ACCEPTED,
    CommentStatus.REJECTED,
    CommentStatus.FAILED,
    CommentStatus.CANCELLED,
)
HEAVY_PAYLOAD_KEYS = frozenset({"originalMarkdown", "replacementMarkdown"})


class CommentService:
    def __init__(
        self,
        comment_repository: CommentRepository,
        outline_repository: OutlineRepository,
        project_repository: ProjectRepository,
        notifier: Notifier | None = None,
    ) -> None:
        self._comments = comment_repository
        self._outline = outline_repository
        self._projects = project_repository
        self._notifier = notifier

    async def _get_project(self, project_id: uuid.UUID) -> None:
        if await self._projects.get(project_id) is None:
            raise NotFound(f"project {project_id} does not exist")

    async def _get_node(self, project_id: uuid.UUID, node_id: uuid.UUID) -> OutlineNode:
        await self._get_project(project_id)
        node = await self._outline.get(node_id)
        if node is None or node.project_id != project_id:
            raise NotFound(f"outline node {node_id} does not exist")
        return node

    async def _get_comment(self, comment_id: uuid.UUID) -> NodeComment:
        comment = await self._comments.get(comment_id)
        if comment is None:
            raise NotFound(f"comment {comment_id} does not exist")
        return comment

    @staticmethod
    def _present(comments: list[NodeComment]) -> list[NodeComment]:
        """Replies carry no state of their own: show the root's anchor/status."""
        roots = {c.id: c for c in comments if c.parent_id is None}
        return [
            replace(c, anchor=roots[c.thread_id].anchor, status=roots[c.thread_id].status)
            if c.parent_id is not None and c.kind == CommentKind.COMMENT and c.thread_id in roots
            else c
            for c in comments
        ]

    @staticmethod
    def _trim(comment: NodeComment) -> NodeComment:
        """The project-wide list (and, for finished suggestions, the node list) leaves out a suggestion's heavy texts
        (`originalMarkdown`, `replacementMarkdown`); the node list and
        `GET /comments/{id}` carry them."""
        if comment.kind != CommentKind.SUGGESTION or not (HEAVY_PAYLOAD_KEYS & comment.payload.keys()):
            return comment
        return replace(
            comment,
            payload={k: v for k, v in comment.payload.items() if k not in HEAVY_PAYLOAD_KEYS},
        )

    async def _present_one(self, comment: NodeComment) -> NodeComment:
        if comment.parent_id is None or comment.kind != CommentKind.COMMENT:
            return comment
        root = await self._comments.get(comment.thread_id)
        return self._present([root, comment])[1] if root is not None else comment

    async def get(self, comment_id: uuid.UUID) -> NodeComment:
        """One card with its full payload (a suggestion's original and
        replacement text included)."""
        return await self._present_one(await self._get_comment(comment_id))

    async def list_for_node(
        self,
        project_id: uuid.UUID,
        node_id: uuid.UUID,
        *,
        kind: CommentKind | None = None,
        status: CommentStatus | None = None,
    ) -> list[NodeComment]:
        """Whole threads (root + live replies); the filters select roots."""
        await self._get_node(project_id, node_id)
        rows = self._present(
            await self._comments.list_threads_for_node(node_id, kind=kind, status=status)
        )
        # Finished suggestions keep their diff but not both full texts.
        return [self._trim(c) if c.status in _TERMINAL_SUGGESTION else c for c in rows]

    async def list_for_project(
        self,
        project_id: uuid.UUID,
        *,
        kind: CommentKind | None = None,
        status: CommentStatus | None = None,
        limit: int,
        offset: int,
    ) -> tuple[list[NodeComment], int]:
        """Like `list_for_node`; `limit`/`offset` page the matching roots and
        the total counts roots."""
        await self._get_project(project_id)
        rows, total = await self._comments.list_threads_for_project(
            project_id, kind=kind, status=status, limit=limit, offset=offset
        )
        return [self._trim(c) for c in self._present(rows)], total

    async def review_overview(self, project_id: uuid.UUID) -> ReviewOverview:
        """Each section's first open review issue and the project's open
        issues by type (issue #310)."""
        await self._get_project(project_id)
        open_reviews = await self._comments.list_open_reviews_for_project(project_id)
        return build_overview(open_reviews, await self._outline.list_citation_texts(project_id))

    async def review_rounds(self, project_id: uuid.UUID, node_id: uuid.UUID) -> list[ReviewRound]:
        """The section's revision rounds (issue #310), each issue linked to the
        section's live review card for it."""
        await self._get_node(project_id, node_id)
        rounds = await self._comments.list_review_rounds(node_id)
        if not rounds:
            return []
        roots, _ = await self._comments.list_reviews_for_node(node_id)
        cards = [row for row in roots if row.deleted_at is None]
        return [
            replace(r, issues=link_cards(r.issues, cards, kept=r.kept, after=r.after_markdown))
            for r in rounds
        ]

    async def create(
        self,
        project_id: uuid.UUID,
        node_id: uuid.UUID,
        user: User,
        *,
        body_markdown: str,
        anchor: dict | None = None,
        parent_id: uuid.UUID | None = None,
    ) -> NodeComment:
        """A human comment (root, optionally anchored) or reply. Threads are
        flat: a reply's `parent_id` and `thread_id` are both the root's id even
        when it answers another reply, it stores no anchor/status of its own,
        and it reopens a resolved root. Replies need a `comment` or `review`
        root (409 under a suggestion)."""
        node = await self._get_node(project_id, node_id)
        comment_id = uuid.uuid4()
        now = datetime.now(timezone.utc)
        stored_anchor: dict | None = None
        status = CommentStatus.OPEN
        thread_id = comment_id
        if parent_id is not None:
            parent = await self._comments.get(parent_id)
            if parent is None or parent.node_id != node_id:
                raise NotFound(f"comment {parent_id} does not exist on this node")
            root = parent if parent.parent_id is None else await self._comments.get(parent.thread_id)
            if root is None:
                raise NotFound(f"comment {parent_id} does not exist on this node")
            if root.kind not in _RESOLVABLE_KINDS:
                raise Conflict(f"cannot reply to a {root.kind.value}")
            thread_id, parent_id = root.id, root.id
        elif anchor is not None:
            stored_anchor = resolve_anchor(node.content_markdown, anchor)
            if not is_resolved(stored_anchor):
                status = CommentStatus.ORPHANED
        created = await self._comments.add(
            NodeComment(
                id=comment_id,
                project_id=project_id,
                node_id=node_id,
                kind=CommentKind.COMMENT,
                author_id=user.id,
                anchor=stored_anchor,
                status=status,
                thread_id=thread_id,
                parent_id=parent_id,
                body_markdown=body_markdown,
                payload={},
                created_at=now,
                updated_at=now,
                author_name=user.display_name,
            )
        )
        if self._notifier is not None:
            await self._notifier.commented(created)
        return await self._present_one(created)

    async def edit(self, comment_id: uuid.UUID, user: User, *, body_markdown: str) -> NodeComment:
        comment = await self._get_comment(comment_id)
        if comment.kind != CommentKind.COMMENT or comment.author_id != user.id:
            raise Forbidden("only the author can edit a comment", code="not_author")
        comment.body_markdown = body_markdown
        comment.edited_at = comment.updated_at = datetime.now(timezone.utc)
        updated = await self._comments.update(comment, fields=("body_markdown", "edited_at"))
        return await self._present_one(updated)

    async def delete(self, comment_id: uuid.UUID, access: ProjectAccess) -> None:
        """Soft-delete. Author only; rows without an author (copilot/reviewer
        cards) can be dismissed by whoever may dismiss reviewer issues. Deleting
        a root removes its whole thread."""
        comment = await self._get_comment(comment_id)
        if comment.kind == CommentKind.REVIEW or (
            comment.kind == CommentKind.SUGGESTION and comment.author_id is None
        ):
            access.require(Capability.dismiss_review)
        elif comment.author_id != access.user_id:
            raise Forbidden("only the author can delete a comment", code="not_author")
        if comment.parent_id is None:
            await self._comments.soft_delete_thread(comment.thread_id)
        else:
            await self._comments.soft_delete(comment.id)

    async def set_resolved(
        self, comment_id: uuid.UUID, access: ProjectAccess, *, resolved: bool
    ) -> NodeComment:
        """Resolve or reopen a thread: a reviewer issue needs `dismiss_review`;
        a comment thread `resolve`, or `resolve_own` for one the user started."""
        comment = await self._get_comment(comment_id)
        if comment.parent_id is not None:
            raise Conflict("only a thread's first comment can be resolved or reopened")
        if comment.kind not in _RESOLVABLE_KINDS:
            raise Conflict(f"a {comment.kind.value} cannot be resolved")
        if comment.kind == CommentKind.REVIEW:
            access.require(Capability.dismiss_review)
        elif comment.author_id != access.user_id or not access.has(Capability.resolve_own):
            access.require(Capability.resolve)
        fields: tuple[str, ...] = ("status",)
        if resolved:
            comment.status = CommentStatus.RESOLVED
            if comment.kind == CommentKind.REVIEW:
                # A person dismissed it: a later review does not bring it back reworded (#434).
                comment.payload = {**comment.payload, DISMISSED: True}
                fields = ("status", "payload")
        else:
            comment.status = CommentStatus.OPEN
            comment.status = reanchored_status(comment, comment.anchor)
        comment.updated_at = datetime.now(timezone.utc)
        return await self._comments.update(comment, fields=fields)
