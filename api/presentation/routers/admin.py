"""The administrators' accounts screen (issue #348). Every route needs `users.is_admin`, which
only the CLI grants (`python -m api.scripts.users set-admin`)."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, status

from api.application.accounts import AccountService, IssuedLink
from api.domain.models import User
from api.presentation.access import admin_only
from api.presentation.deps import get_account_service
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
