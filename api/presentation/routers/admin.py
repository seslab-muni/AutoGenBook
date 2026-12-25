"""The administrators' accounts screen (issue #348) and the access requests on it (issue #355). Every route needs `users.is_admin`, which
only the CLI grants (`python -m api.scripts.users set-admin`)."""

from __future__ import annotations

import uuid
from datetime import datetime

from typing import Literal

from fastapi import APIRouter, Depends, Query, status

from api.application.access_requests import AccessRequestService
from api.application.accounts import AccountService, IssuedLink
from api.domain.models import AccessRequest, AccessRequestStatus, User
from api.presentation.access import admin_only
from api.application.usage import UsageService
from api.presentation.deps import get_access_request_service, get_account_service, get_usage_service
from api.presentation.routers.usage import period
from api.presentation.schemas.usage import UsageReport
from api.presentation.schemas.access_requests import (
    AccessRequestApproval,
    AccessRequestList,
    AccessRequestOut,
    AccessRequestsDeleted,
)
from api.presentation.schemas.accounts import (
    Account,
    AccountCreate,
    AccountList,
    AccountUpdate,
    CreatedAccount,
    OneTimeLink,
)

router = APIRouter(prefix="/admin", tags=["admin"], dependencies=[Depends(admin_only)])


def _link(link: IssuedLink) -> OneTimeLink:
    return OneTimeLink(token=link.token, expires_at=link.expires_at)


async def _account(service: AccountService, user_id: uuid.UUID) -> Account:
    for summary in await service.list():
        if summary.id == user_id:
            return Account.model_validate(summary)
    raise AssertionError("an account just written is listed")


@router.get("/usage", response_model=UsageReport)
async def usage(
    window: tuple[datetime | None, datetime | None] = Depends(period),
    service: UsageService = Depends(get_usage_service),
) -> UsageReport:
    """What every account's runs and copilot requests consumed, per account and
    project (issue #364)."""
    since, until = window
    return UsageReport.of(await service.report(since=since, until=until))


@router.get("/users", response_model=AccountList)
async def list_accounts(service: AccountService = Depends(get_account_service)) -> AccountList:
    """Every account: whether it is active or an administrator, whether it stored an LLM key
    (never the key), how many live projects it owns."""
    return AccountList(items=[Account.model_validate(s) for s in await service.list()])


@router.post("/users", response_model=CreatedAccount, status_code=status.HTTP_201_CREATED)
async def create_account(
    body: AccountCreate,
    admin: User = Depends(admin_only),
    service: AccountService = Depends(get_account_service),
) -> CreatedAccount:
    """A new account with no usable password, and the one-time link that sets one (`409
    account_exists`)."""
    user, link = await service.create(email=body.email, display_name=body.display_name, by=admin.id)
    return CreatedAccount(account=await _account(service, user.id), link=_link(link))


@router.patch("/users/{user_id}", response_model=Account)
async def update_account(
    user_id: uuid.UUID,
    body: AccountUpdate,
    admin: User = Depends(admin_only),
    service: AccountService = Depends(get_account_service),
) -> Account:
    """Deactivate (its sessions end at once, its unused password links stop working) or
    reactivate an account. `422 cannot_deactivate_self`, `404 user_not_found`."""
    await service.set_active(user_id, body.is_active, by=admin.id)
    return await _account(service, user_id)


@router.post("/users/{user_id}/password-link", response_model=OneTimeLink)
async def password_link(
    user_id: uuid.UUID,
    admin: User = Depends(admin_only),
    service: AccountService = Depends(get_account_service),
) -> OneTimeLink:
    """A one-time link that sets a new password (and signs the account out elsewhere once
    used); replaces the account's earlier unused links. `422 inactive_user`."""
    return _link(await service.password_link(user_id, by=admin.id))


# ------------------------------------------------------------- access requests (issue #355)
def _request(request: AccessRequest) -> AccessRequestOut:
    return AccessRequestOut.model_validate(request)


@router.get("/access-requests", response_model=AccessRequestList)
async def list_access_requests(
    service: AccessRequestService = Depends(get_access_request_service),
) -> AccessRequestList:
    """Every request from the public page: the new ones first, then newest first."""
    requests = await service.list()
    return AccessRequestList(
        items=[_request(r) for r in requests],
        new_count=sum(r.status == AccessRequestStatus.new for r in requests),
    )


@router.delete("/access-requests", response_model=AccessRequestsDeleted)
async def delete_access_requests(
    status_: list[Literal["new", "dismissed"]] = Query(alias="status", min_length=1),
    service: AccessRequestService = Depends(get_access_request_service),
) -> AccessRequestsDeleted:
    """Delete every request with the given status(es) for good - `?status=new`, `dismissed` or
    both (a flood, or what was dealt with); approved requests stay. `{deleted}`."""
    deleted = await service.delete_all({AccessRequestStatus(s) for s in status_})
    return AccessRequestsDeleted(deleted=deleted)


@router.post("/access-requests/{request_id}/approve", response_model=AccessRequestApproval)
async def approve_access_request(
    request_id: uuid.UUID,
    admin: User = Depends(admin_only),
    service: AccessRequestService = Depends(get_access_request_service),
    accounts: AccountService = Depends(get_account_service),
) -> AccessRequestApproval:
    """Create the account and its one-time password link, as `POST /admin/users` does. When the
    address has an account by then, the request is approved with it and there is no link
    (`accountExisted`). `409 access_request_decided` for an approved request, `404
    access_request_not_found`."""
    approval = await service.approve(request_id, by=admin.id)
    return AccessRequestApproval(
        request=_request(approval.request),
        account=await _account(accounts, approval.user.id),
        link=_link(approval.link) if approval.link is not None else None,
        account_existed=approval.account_existed,
    )


@router.post("/access-requests/{request_id}/dismiss", response_model=AccessRequestOut)
async def dismiss_access_request(
    request_id: uuid.UUID,
    admin: User = Depends(admin_only),
    service: AccessRequestService = Depends(get_access_request_service),
) -> AccessRequestOut:
    """Dismiss a new request (it stays, marked; it can still be approved or deleted). `409
    access_request_decided`, `404 access_request_not_found`."""
    return _request(await service.dismiss(request_id, by=admin.id))


@router.delete("/access-requests/{request_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_access_request(
    request_id: uuid.UUID,
    service: AccessRequestService = Depends(get_access_request_service),
) -> None:
    """Delete a request for good - a new or dismissed one: its person never became a user. `409
    access_request_approved` (an approved request stays), `404 access_request_not_found`."""
    await service.delete(request_id)
