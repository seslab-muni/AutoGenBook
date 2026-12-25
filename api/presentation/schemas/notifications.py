from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import ConfigDict

from api.domain.models import NotificationKind, ProjectRole
from api.presentation.schemas.common import BaseSchema, Page


class NotificationOut(BaseSchema):
    """One line of a person's notifications (issue #383). What it names depends on `kind`:
    the project (not for `access_request`, and for `member_removed` only its title as it was
    then), the section, comment or run it is about while they exist, who did it (`actorName`;
    for `access_request` the name the request gives), the role given (`member_added`,
    `role_changed`, `invite_accepted`), the start of a comment (`excerpt`) and how many
    comments or suggestions one line stands for (`count`). An `access_request` line is unread
    while the request waits and cannot be marked read."""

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


class NotificationList(Page[NotificationOut]):
    unread: int


class UnreadCount(BaseSchema):
    """`unread` counts every unread line, `accessRequests` those of them that are requests for an
    account (administrators only; 0 for anyone else)."""

    unread: int
    access_requests: int


class NotificationUpdate(BaseSchema):
    model_config = ConfigDict(extra="forbid")

    read: bool


class NotificationsMarked(BaseSchema):
    changed: int
