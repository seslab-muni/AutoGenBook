"""Who is in a project and in what role (issue #341)."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from api.application.access import Capability, ProjectAccess
from api.application.accounts import AccountService
from api.application.members import MembershipService
from api.core.db import get_session
from api.core.errors import NotFound
from api.domain.models import AccountToken, Project, ProjectMember, ProjectRole
from api.domain.ports import UserRepository
from api.infrastructure.db.user_repository import SqlAlchemyUserRepository
from api.presentation.access import project_rule
from api.presentation.deps import get_account_service, get_membership_service
from api.presentation.schemas.members import (
    Invite,
    InviteCreate,
    InviteDomain,
    InviteLink,
    InviteList,
    Member,
    MemberCreate,
    MemberList,
    MemberUpdate,
    OwnerTransfer,
)

router = APIRouter(prefix="/projects/{project_id}", tags=["members"])


def _users(session: AsyncSession = Depends(get_session)) -> UserRepository:
    return SqlAlchemyUserRepository(session)


def _member(member: ProjectMember) -> Member:
    return Member(
        user_id=member.user_id,
        email=member.email,
        display_name=member.display_name,
        role=member.role,
        is_active=member.is_active,
        added_at=member.created_at,
    )


async def _list(
    project: Project, members: list[ProjectMember], users: UserRepository, accounts: AccountService
) -> MemberList:
    owner = await users.get_by_id(project.owner_id)
    items = [_member(member) for member in members]
    if owner is not None:
        items.insert(
            0,
            Member(
                user_id=owner.id,
                email=owner.email,
                display_name=owner.display_name,
                role=ProjectRole.owner,
                is_active=owner.is_active,
            ),
        )
    return MemberList(
        items=items,
        invites_enabled=accounts.invites_enabled,
        invite_domains=[
            InviteDomain(domain=entry.domain, subdomains=entry.subdomains)
            for entry in accounts.invite_domains.entries
        ],
    )


@router.get("/members", response_model=MemberList)
async def list_members(
    project_id: uuid.UUID,
    service: MembershipService = Depends(get_membership_service),
    users: UserRepository = Depends(_users),
    accounts: AccountService = Depends(get_account_service),
    access: ProjectAccess = Depends(project_rule(Capability.read)),
) -> MemberList:
    """The owner and the members; every member may see them."""
    project, members = await service.list(project_id)
    return await _list(project, members, users, accounts)


@router.post("/members", response_model=Member, status_code=status.HTTP_201_CREATED)
async def add_member(
    project_id: uuid.UUID,
    body: MemberCreate,
    service: MembershipService = Depends(get_membership_service),
    access: ProjectAccess = Depends(project_rule(Capability.share)),
) -> Member:
    """Give an existing active account a role: `404 user_not_found` for an
    e-mail with no active account, `409 already_member`, `422 already_owner`."""
    member = await service.share(project_id, email=body.email, role=body.role, by=access.user_id)
    return _member(member)


@router.patch("/members/{user_id}", response_model=Member)
async def update_member(
    project_id: uuid.UUID,
    user_id: uuid.UUID,
    body: MemberUpdate,
    service: MembershipService = Depends(get_membership_service),
    access: ProjectAccess = Depends(project_rule(Capability.share)),
) -> Member:
    """Change a member's role (`404 member_not_found`). Losing `run` cancels
    the runs they queued here; losing `suggest` their running revisions."""
    return _member(await service.set_role(project_id, user_id, body.role, by=access.user_id))


@router.delete("/members/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_member(
    project_id: uuid.UUID,
    user_id: uuid.UUID,
    service: MembershipService = Depends(get_membership_service),
    access: ProjectAccess = Depends(project_rule(Capability.read)),
) -> Response:
    """Remove a member (`share`), or leave (any member, for themselves). The
    owner cannot leave (`409 owner_cannot_leave`): transfer first. Their queued
    runs here and running revisions are cancelled; a running run finishes."""
    if user_id != access.user_id:
        access.require(Capability.share)
    await service.remove(project_id, user_id, by=access.user_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/owner", response_model=MemberList)
async def transfer_project(
    project_id: uuid.UUID,
    body: OwnerTransfer,
    service: MembershipService = Depends(get_membership_service),
    users: UserRepository = Depends(_users),
    accounts: AccountService = Depends(get_account_service),
    access: ProjectAccess = Depends(project_rule(Capability.transfer)),
) -> MemberList:
    """Hand the project to one of its members; the previous owner becomes an
    editor. `404 member_not_found` for anyone else, `422 inactive_user`."""
    new_owner = await users.get_by_id(body.user_id)
    if new_owner is None:
        raise NotFound(f"user {body.user_id} is not a member of this project", code="member_not_found")
    await service.transfer(project_id, new_owner, by=access.user_id, require_member=True)
    project, members = await service.list(project_id)
    return await _list(project, members, users, accounts)


def _invite(token: AccountToken) -> Invite:
    if token.role is None:  # impossible: the CHECK constraint requires an invite's role
        raise RuntimeError(f"invite {token.id} has no role")
    return Invite(
        id=token.id,
        email=token.email,
        role=token.role,
        created_at=token.created_at,
        expires_at=token.expires_at,
        invited_by=token.created_by,
    )


@router.post("/invites", response_model=InviteLink, status_code=status.HTTP_201_CREATED)
async def create_invite(
    project_id: uuid.UUID,
    body: InviteCreate,
    accounts: AccountService = Depends(get_account_service),
    access: ProjectAccess = Depends(project_rule(Capability.share)),
) -> InviteLink:
    """A one-time link that lets `email` join with `role` (issue #348). The same answer whether
    or not the e-mail has an account; it replaces that e-mail's pending invite. `403
    invites_disabled`, `422 already_owner` (the owner's own address), `422
    email_domain_not_allowed` (outside `ACCOUNT_EMAIL_DOMAINS`, issue #355)."""
    invite, link = await accounts.invite(project_id, email=body.email, role=body.role, by=access.user_id)
    return InviteLink(invite=_invite(invite), token=link.token)


@router.get("/invites", response_model=InviteList)
async def list_invites(
    project_id: uuid.UUID,
    accounts: AccountService = Depends(get_account_service),
    access: ProjectAccess = Depends(project_rule(Capability.share)),
) -> InviteList:
    """The project's invites that can still be used, newest first (the owner's view)."""
    return InviteList(items=[_invite(t) for t in await accounts.invites(project_id)])


@router.delete("/invites/{invite_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_invite(
    project_id: uuid.UUID,
    invite_id: uuid.UUID,
    accounts: AccountService = Depends(get_account_service),
    access: ProjectAccess = Depends(project_rule(Capability.share)),
) -> Response:
    """Revoke a pending invite: its link stops working. `404 invite_not_found`."""
    await accounts.revoke_invite(project_id, invite_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
