"""In-app notifications (issue #383). There is no mail server: what needs a person reaches
them in the app, as a row of `notifications` for each recipient.

**Who learns what.** Nobody is told about what they did themselves.

- `run_succeeded` / `run_failed`: whoever started the run, when it ends, if it is something a
  person plausibly walked away from (`notifies_starter`, issue #410): a failure always, a
  generation or a regenerate run always, any other run (an export, a citation check, an outline
  proposal) only when it took `WATCHED_RUN_S` or more from the click to its end - a Word export
  or a three-second check ends under its starter's eyes. A cancelled run is someone's decision
  and tells nobody.
- `member_added`, `role_changed`, `member_removed`: the member (a transfer tells the new owner
  and, unless they did it, the previous one).
- `invite_accepted`: the project's owner, when someone joins through an invite link.
- `comment_reply`: everyone who wrote in a thread, when someone replies in it.
- `section_comment`: everyone whose text is in a section's history (a run they started, a
  save, an accepted suggestion, a restore - `section_writers`), when someone comments on it.
- `suggestion_pending`: those writers of the section who may accept suggestions, when a
  copilot suggestion someone asked for is ready (the owner when there is no such writer).
- `access_request`: administrators, while a request for an account is `new`. It is not
  stored: the list reads the `access_requests` rows, so the bell and the count on the Accounts
  entry are one number, and a decided request leaves both at once.

At the time of writing a recipient must be in the project. Repeated comments by one person in one
section fold into their recipient's unread line (`coalesce`); the line counts and quotes only
those still there. Suggestions are not folded: each waits, and is decided, on its own.

**Read-time authorization** (`visible`). What a list shows is decided when it is read, from the
recipient's role *now*: someone no longer in the project (removed, left, or the project
deleted) sees only `member_removed`, which carries the project's title as it was then and
nothing else; a subject that is gone (a deleted section, comment or run) hides its line; an
invite's acceptance is shown to the owner only, a waiting suggestion only while it waits and
only to someone who may still accept it.

**How long.** Rows older than `NOTIFICATIONS_KEEP_DAYS` (90) are never listed and are deleted
for good by the worker's housekeeping sweep; each person keeps their newest
`NOTIFICATIONS_PER_USER` (200), older ones are deleted when a new one is written.
"""

from __future__ import annotations

import logging
import re
import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from api.application.access import ROLE_CAPABILITIES, Capability
from api.core.errors import NotFound
from api.core.settings import Settings
from api.domain.models import (
    CommentKind,
    CommentStatus,
    NewNotification,
    NodeComment,
    Notification,
    NotificationKind,
    Project,
    ProjectRole,
    Run,
    RunKind,
    RunStatus,
    User,
)
from api.domain.ports import AccessRequestRepository, NotificationRepository

logger = logging.getLogger(__name__)

EXCERPT_CHARS = 160
# Issue #410: a run that ends this soon after its starter asked for it ended while they watched
# (an export's dialog stays open, a citation check shows its progress). Counted from `queued_at`,
# so a wait in the queue counts. A judgement: on dev every export (small books, PDF and Word) took
# 8-9 s and the one citation check 2 s, while a 60-page book's check with every citation new is
# estimated at 3-4 minutes and LuaLaTeX on a long book takes minutes - those a person leaves.
WATCHED_RUN_S = 120
_ALWAYS_TOLD = frozenset({RunKind.full, RunKind.regenerate_section})


def notifies_starter(run: Run) -> bool:
    """Whether a finished run tells whoever started it (the module's "Who learns what")."""
    if run.status == RunStatus.failed or run.kind in _ALWAYS_TOLD:
        return True
    if run.status != RunStatus.succeeded or run.finished_at is None:
        return False
    return (run.finished_at - run.queued_at).total_seconds() >= WATCHED_RUN_S


def excerpt(text: str | None) -> str | None:
    """The first `EXCERPT_CHARS` of a comment, on one line."""
    if not text:
        return None
    flat = re.sub(r"\s+", " ", text).strip()
    if len(flat) <= EXCERPT_CHARS:
        return flat or None
    return flat[: EXCERPT_CHARS - 1].rstrip() + "…"


def visible(notification: Notification) -> bool:
    """Whether the recipient may see `notification` now (see the module docstring)."""
    kind = notification.kind
    if kind == NotificationKind.member_removed:
        return True
    if notification.role is None:
        return False
    capabilities = ROLE_CAPABILITIES[notification.role]
    if kind in (NotificationKind.run_succeeded, NotificationKind.run_failed):
        return notification.run_live
    if kind in (NotificationKind.member_added, NotificationKind.role_changed):
        return True
    if kind == NotificationKind.invite_accepted:
        return Capability.share in capabilities
    if kind in (NotificationKind.comment_reply, NotificationKind.section_comment):
        return notification.comment_live and notification.node_live
    if kind == NotificationKind.suggestion_pending:
        return (
            Capability.accept_suggestions in capabilities
            and notification.comment_live
            and notification.node_live
            and notification.comment_status == CommentStatus.PENDING
        )
    return False


def kept_since(settings: Settings) -> datetime:
    """Notifications created before this are expired: never listed, then pruned."""
    return datetime.now(timezone.utc) - timedelta(days=settings.notifications_keep_days)


async def prune_notifications(notifications: NotificationRepository, settings: Settings) -> int:
    """Delete every expired notification for good (the worker's housekeeping sweep)."""
    return await notifications.prune(kept_since(settings))


@dataclass(frozen=True)
class NotificationView:
    """One line of a person's notifications, as the API shows it."""

    id: uuid.UUID
    kind: NotificationKind
    created_at: datetime
    read: bool
    project_id: uuid.UUID | None = None
    project_title: str | None = None
    node_id: uuid.UUID | None = None
    node_title: str | None = None
    comment_id: uuid.UUID | None = None
    run_id: uuid.UUID | None = None
    run_kind: str | None = None
    actor_name: str | None = None
    role: ProjectRole | None = None
    excerpt: str | None = None
    count: int = 1


def _view(notification: Notification) -> NotificationView:
    payload = notification.payload
    if notification.kind == NotificationKind.member_removed:
        # The title it had then, and nothing the project holds now.
        return NotificationView(
            id=notification.id,
            kind=notification.kind,
            created_at=notification.created_at,
            read=notification.read_at is not None,
            project_title=payload.get("projectTitle"),
            actor_name=None,
        )
    role = payload.get("role")
    return NotificationView(
        id=notification.id,
        kind=notification.kind,
        created_at=notification.created_at,
        read=notification.read_at is not None,
        project_id=notification.project_id,
        project_title=notification.project_title,
        node_id=notification.node_id if notification.node_live else None,
        node_title=notification.node_title if notification.node_live else None,
        comment_id=notification.comment_id if notification.comment_live else None,
        run_id=notification.run_id if notification.run_live else None,
        run_kind=payload.get("runKind"),
        actor_name=notification.actor_name,
        role=ProjectRole(role) if role else None,
        excerpt=excerpt(notification.comment_body) if notification.comment_live else None,
        count=int(payload.get("count", 1)),
    )


@dataclass(frozen=True)
class NotificationPage:
    items: list[NotificationView]
    total: int
    unread: int


class NotificationService:
    """A person's own notifications: list, count, read and unread."""

    def __init__(
        self,
        notifications: NotificationRepository,
        access_requests: AccessRequestRepository,
        settings: Settings,
    ) -> None:
        self._notifications = notifications
        self._requests = access_requests
        self._settings = settings

    def _since(self) -> datetime:
        return kept_since(self._settings)

    async def _visible(self, user: User, *, unread_only: bool, bodies: bool = True) -> list[NotificationView]:
        rows = await self._notifications.list_for(
            user.id, unread_only=unread_only, since=self._since(), bodies=bodies
        )
        views = [_view(row) for row in rows if visible(row)]
        if user.is_admin:
            views.extend(
                NotificationView(
                    id=request.id,
                    kind=NotificationKind.access_request,
                    created_at=request.created_at,
                    read=False,
                    actor_name=request.display_name,
                )
                for request in await self._requests.list_new()
            )
            views.sort(key=lambda view: view.created_at, reverse=True)
        return views

    async def page(self, user: User, *, limit: int, offset: int) -> NotificationPage:
        views = await self._visible(user, unread_only=False)
        return NotificationPage(
            items=views[offset : offset + limit],
            total=len(views),
            unread=sum(1 for view in views if not view.read),
        )

    async def unread(self, user: User) -> tuple[int, int]:
        """How many unread lines the user has, and how many of them are access requests (the
        count the Accounts entry shows: the same rows, read in the same request)."""
        views = await self._visible(user, unread_only=True, bodies=False)
        return len(views), sum(1 for view in views if view.kind == NotificationKind.access_request)

    async def mark(self, user: User, notification_id: uuid.UUID, *, read: bool) -> NotificationView:
        """Mark one of the user's own visible notifications read or unread; any other id
        (someone else's, hidden, an access request) answers 404."""
        rows = await self._notifications.list_for(user.id, unread_only=False, since=self._since())
        row = next((r for r in rows if r.id == notification_id and visible(r)), None)
        if row is None:
            raise NotFound(f"notification {notification_id} does not exist", code="notification_not_found")
        await self._notifications.mark_read(user.id, [row.id], read=read)
        row.read_at = datetime.now(timezone.utc) if read else None
        return _view(row)

    async def mark_all_read(self, user: User) -> int:
        """Mark the user's visible unread notifications read; hidden ones stay as they are (so
        the answer counts only what the user can see, and a member added again finds the
        lines they never saw still unread)."""
        rows = await self._notifications.list_for(user.id, unread_only=True, since=self._since(), bodies=False)
        ids = [row.id for row in rows if visible(row)]
        if not ids:
            return 0
        return await self._notifications.mark_read(user.id, ids, read=True)


class Notifier:
    """Writes notifications where something happens. Best effort: what the person did has been
    committed by then, so a failure here is logged and costs only the notification."""

    def __init__(self, notifications: NotificationRepository, settings: Settings) -> None:
        self._notifications = notifications
        self._settings = settings

    async def _failed(self, message: str, *args: object) -> None:
        """Log a failure and roll the session back: the caller's action is committed already,
        and its session must stay usable for what the caller reads next (on Postgres a failed
        statement aborts the transaction)."""
        logger.exception("notifications: " + message, *args)
        try:
            await self._notifications.rollback()
        except Exception:  # noqa: BLE001
            logger.exception("notifications: rollback failed")

    async def _send(self, items: Iterable[NewNotification], *, coalesce: bool = False) -> None:
        items = [item for item in items if item.actor_id is None or item.user_id != item.actor_id]
        if not items:
            return
        try:
            await self._notifications.add(
                items,
                coalesce=coalesce,
                keep_per_user=self._settings.notifications_per_user,
                since=kept_since(self._settings),
            )
        except Exception:  # noqa: BLE001 - the action itself is committed already
            await self._failed("could not store %d (%s)", len(items), items[0].kind.value)

    async def _in_project(self, project_id: uuid.UUID, user_ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, ProjectRole] | None:
        """The current roles of `user_ids` in the project; None when they could not be read."""
        try:
            return await self._notifications.roles(project_id, user_ids)
        except Exception:  # noqa: BLE001
            await self._failed("could not read the roles of project %s", project_id)
            return None

    async def run_finished(self, run: Run) -> None:
        if run.started_by is None or run.status not in (RunStatus.succeeded, RunStatus.failed):
            return
        if not notifies_starter(run):
            return
        roles = await self._in_project(run.project_id, [run.started_by])
        if not roles or run.started_by not in roles:
            return
        kind = NotificationKind.run_succeeded if run.status == RunStatus.succeeded else NotificationKind.run_failed
        await self._send(
            [
                NewNotification(
                    user_id=run.started_by,
                    kind=kind,
                    project_id=run.project_id,
                    run_id=run.id,
                    node_id=run.target_node_id,
                    payload={"runKind": run.kind.value},
                )
            ]
        )

    async def member_added(
        self, project_id: uuid.UUID, user_id: uuid.UUID, role: ProjectRole, *, by: uuid.UUID | None
    ) -> None:
        await self._send(
            [
                NewNotification(
                    user_id=user_id,
                    kind=NotificationKind.member_added,
                    project_id=project_id,
                    actor_id=by,
                    payload={"role": role.value},
                )
            ]
        )

    async def role_changed(
        self, project_id: uuid.UUID, user_id: uuid.UUID, role: ProjectRole, *, by: uuid.UUID | None
    ) -> None:
        await self._send(
            [
                NewNotification(
                    user_id=user_id,
                    kind=NotificationKind.role_changed,
                    project_id=project_id,
                    actor_id=by,
                    payload={"role": role.value},
                )
            ]
        )

    async def member_removed(self, project: Project, user_id: uuid.UUID, *, by: uuid.UUID | None) -> None:
        """Someone who leaves did it themselves and is not told."""
        await self._send(
            [
                NewNotification(
                    user_id=user_id,
                    kind=NotificationKind.member_removed,
                    project_id=project.id,
                    actor_id=by,
                    payload={"projectTitle": project.title},
                )
            ]
        )

    async def invite_accepted(self, project: Project, member: User, role: ProjectRole) -> None:
        await self._send(
            [
                NewNotification(
                    user_id=project.owner_id,
                    kind=NotificationKind.invite_accepted,
                    project_id=project.id,
                    actor_id=member.id,
                    payload={"role": role.value},
                )
            ]
        )

    async def commented(self, comment: NodeComment) -> None:
        """A person's comment or reply: the thread's people, then the section's writers."""
        if comment.kind != CommentKind.COMMENT or comment.author_id is None:
            return
        try:
            thread = (
                await self._notifications.thread_people(comment.thread_id)
                if comment.parent_id is not None
                else set()
            )
            writers = await self._notifications.section_writers(comment.node_id)
        except Exception:  # noqa: BLE001
            await self._failed("could not read who follows comment %s", comment.id)
            return
        roles = await self._in_project(comment.project_id, thread | writers)
        if roles is None:
            return
        items = [
            NewNotification(
                user_id=user_id,
                kind=NotificationKind.comment_reply if user_id in thread else NotificationKind.section_comment,
                project_id=comment.project_id,
                actor_id=comment.author_id,
                node_id=comment.node_id,
                comment_id=comment.id,
            )
            for user_id in sorted(thread | writers, key=str)
            if user_id in roles
        ]
        await self._send(items, coalesce=True)

    async def suggestion_pending(self, suggestion: NodeComment) -> None:
        """A copilot suggestion someone asked for is ready: those writers of the section who
        may accept it; when there is none and the one who asked may not accept it either, the
        owner."""
        if suggestion.kind != CommentKind.SUGGESTION or suggestion.author_id is None:
            return
        try:
            writers = await self._notifications.section_writers(suggestion.node_id)
        except Exception:  # noqa: BLE001
            await self._failed("could not read the writers of section %s", suggestion.node_id)
            return
        roles = await self._in_project(suggestion.project_id, writers | {suggestion.author_id})
        if roles is None:
            return
        may_accept = {u for u, r in roles.items() if Capability.accept_suggestions in ROLE_CAPABILITIES[r]}
        recipients = may_accept - {suggestion.author_id}
        if not recipients and suggestion.author_id not in may_accept:
            # Nobody who wrote the section may accept it, nor may the one who asked: the owner.
            try:
                owner = await self._notifications.owner_of(suggestion.project_id)
            except Exception:  # noqa: BLE001
                await self._failed("could not read the owner of project %s", suggestion.project_id)
                return
            recipients = {owner} if owner is not None else set()
        await self._send(
            [
                NewNotification(
                    user_id=user_id,
                    kind=NotificationKind.suggestion_pending,
                    project_id=suggestion.project_id,
                    actor_id=suggestion.author_id,
                    node_id=suggestion.node_id,
                    comment_id=suggestion.id,
                )
                for user_id in sorted(recipients, key=str)
            ]
        )
