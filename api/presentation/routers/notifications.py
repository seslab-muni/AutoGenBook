"""A person's own in-app notifications (issue #383). Every route is the signed-in user's:
nobody can read or mark anyone else's, and what a list shows is authorized when it is read
(`api.application.notifications.visible`)."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends

from api.application.notifications import NotificationService, NotificationView
from api.domain.models import User
from api.presentation.access import signed_in
from api.presentation.deps import get_notification_service
from api.presentation.schemas.common import PageParams
from api.presentation.schemas.notifications import (
    NotificationList,
    NotificationOut,
    NotificationsMarked,
    NotificationUpdate,
    UnreadCount,
)

router = APIRouter(prefix="/notifications", tags=["notifications"])


def _out(view: NotificationView) -> NotificationOut:
    return NotificationOut.model_validate(view, from_attributes=True)


@router.get("", response_model=NotificationList)
async def list_notifications(
    params: PageParams = Depends(),
    user: User = Depends(signed_in),
    service: NotificationService = Depends(get_notification_service),
) -> NotificationList:
    """Newest first, read and unread, with `unread` (the same number as `GET
    /notifications/unread`)."""
    page = await service.page(user, limit=params.limit, offset=params.offset)
    return NotificationList(
        items=[_out(view) for view in page.items],
        total=page.total,
        limit=params.limit,
        offset=params.offset,
        unread=page.unread,
    )


@router.get("/unread", response_model=UnreadCount)
async def unread_notifications(
    user: User = Depends(signed_in),
    service: NotificationService = Depends(get_notification_service),
) -> UnreadCount:
    """How many unread notifications the user has, and how many of them are waiting access
    requests - what the app polls (the bell and the Accounts entry show these two)."""
    unread, access_requests = await service.unread(user)
    return UnreadCount(unread=unread, access_requests=access_requests)


@router.post("/read", response_model=NotificationsMarked)
async def mark_all_notifications_read(
    user: User = Depends(signed_in),
    service: NotificationService = Depends(get_notification_service),
) -> NotificationsMarked:
    """Mark every notification read (a waiting access request stays unread until it is
    decided). `{changed}`."""
    return NotificationsMarked(changed=await service.mark_all_read(user))


@router.patch("/{notification_id}", response_model=NotificationOut)
async def update_notification(
    notification_id: uuid.UUID,
    body: NotificationUpdate,
    user: User = Depends(signed_in),
    service: NotificationService = Depends(get_notification_service),
) -> NotificationOut:
    """Mark one read or unread: `{read}`. `404 notification_not_found` for an id that is not
    one of the user's visible notifications (or is an access request)."""
    return _out(await service.mark(user, notification_id, read=body.read))
