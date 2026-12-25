"""Who is in a project and in what role (issue #341). One owner
(`projects.owner_id`), any number of members (editor, reviewer, reader). Used
by the admin CLI (`api.scripts.projects`) and the members API."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

from api.application.access import ROLE_CAPABILITIES, Capability
from api.core.errors import Conflict, NotFound, ValidationFailed
from api.domain.models import MEMBER_ROLES, Project, ProjectMember, ProjectRole, User
from api.domain.ports import MemberRepository, ProjectRepository, UserRepository

if TYPE_CHECKING:
    from api.application.notifications import Notifier
    from api.application.revisions import RevisionService
    from api.application.runs import RunService


def member_role(value: str | ProjectRole) -> ProjectRole:
    """`value` as a role a member may hold; `ValidationFailed` otherwise (the
    owner is never a member: ownership moves by `transfer`)."""
    try:
        role = ProjectRole(value)
    except ValueError:
        role = None
    if role not in MEMBER_ROLES:
        allowed = ", ".join(r.value for r in MEMBER_ROLES)
        raise ValidationFailed(f"role must be one of {allowed}", code="invalid_role")
    return role


class MemberWork:
    """What a member who loses a right leaves behind (decision 15 of #341):
    the runs they queued and have not started are cancelled once they may no
    longer `run`, their running copilot revisions once they may no longer
    `suggest`. A run already running finishes (an editor can cancel it); their
    pending suggestions stay for the editors to accept or reject."""

    def __init__(self, runs: RunService, revisions: RevisionService) -> None:
        self._runs = runs
        self._revisions = revisions

    async def reduce(
        self, project_id: uuid.UUID, user_id: uuid.UUID, role: ProjectRole | None, *, by: uuid.UUID | None
    ) -> None:
        capabilities = ROLE_CAPABILITIES[role] if role is not None else frozenset()
        if Capability.run not in capabilities:
            await self._runs.cancel_queued_of(project_id, user_id)
        if Capability.suggest not in capabilities:
            await self._revisions.cancel_running_of(project_id, user_id, by=by)


class MembershipService:
    def __init__(
        self,
        members: MemberRepository,
        projects: ProjectRepository,
        users: UserRepository,
        work: MemberWork | None = None,
        notifier: Notifier | None = None,
    ) -> None:
        self._members = members
        self._projects = projects
        self._users = users
        self._work = work
        self._notifier = notifier

    async def _project(self, project_id: uuid.UUID) -> Project:
        project = await self._projects.get(project_id)
        if project is None:
            raise NotFound(f"project {project_id} does not exist")
        return project

    async def _member(self, project_id: uuid.UUID, user_id: uuid.UUID) -> ProjectMember:
        member = await self._members.get(project_id, user_id)
        if member is None:
            raise NotFound(f"user {user_id} is not a member of this project", code="member_not_found")
        return member

    async def list(self, project_id: uuid.UUID) -> tuple[Project, list[ProjectMember]]:
        """The project (its owner) and its live members."""
        return await self._project(project_id), await self._members.list(project_id)

    async def share(
        self,
        project_id: uuid.UUID,
        *,
        email: str,
        role: str | ProjectRole,
        by: uuid.UUID | None,
    ) -> ProjectMember:
        """Give the active account `email` `role` in the project."""
        role = member_role(role)
        project = await self._project(project_id)
        user = await self._users.get_by_email(email)
        if user is None or not user.is_active:
            raise NotFound("there is no active account with that e-mail", code="user_not_found")
        if user.id == project.owner_id:
            raise ValidationFailed("that account owns the project", code="already_owner")
        if await self._members.get(project_id, user.id) is not None:
            raise Conflict("that account is already a member", code="already_member")
        await self._members.add(project_id, user.id, role, added_by=by)
        if self._notifier is not None:
            await self._notifier.member_added(project_id, user.id, role, by=by)
        return await self._member(project_id, user.id)

    async def set_role(
        self,
        project_id: uuid.UUID,
        user_id: uuid.UUID,
        role: str | ProjectRole,
        *,
        by: uuid.UUID | None = None,
    ) -> ProjectMember:
        role = member_role(role)
        await self._project(project_id)
        previous = await self._member(project_id, user_id)
        if not await self._members.set_role(project_id, user_id, role):
            # Removed (or made owner) in the meantime: nothing of theirs to reduce here.
            raise NotFound(f"user {user_id} is not a member of this project", code="member_not_found")
        if self._work is not None:
            await self._work.reduce(project_id, user_id, role, by=by)
        if self._notifier is not None and previous.role != role:
            await self._notifier.role_changed(project_id, user_id, role, by=by)
        return await self._member(project_id, user_id)

    async def remove(self, project_id: uuid.UUID, user_id: uuid.UUID, *, by: uuid.UUID | None) -> None:
        """End `user_id`'s membership (removed by the owner, or left)."""
        project = await self._project(project_id)
        if user_id == project.owner_id:
            raise Conflict(
                "the owner cannot leave; transfer the project first", code="owner_cannot_leave"
            )
        removed = await self._members.get(project_id, user_id) is not None and await self._members.remove(
            project_id, user_id, removed_by=by
        )
        if not removed:
            # Already gone - a retry after a failure below, or a concurrent removal - so make
            # sure their work is stopped, unless they have since become the owner.
            if self._work is not None and user_id != (await self._project(project_id)).owner_id:
                await self._work.reduce(project_id, user_id, None, by=by)
            raise NotFound(f"user {user_id} is not a member of this project", code="member_not_found")
        if self._work is not None:
            await self._work.reduce(project_id, user_id, None, by=by)
        if self._notifier is not None:
            await self._notifier.member_removed(project, user_id, by=by)

    async def transfer(
        self,
        project_id: uuid.UUID,
        new_owner: User,
        *,
        by: uuid.UUID | None,
        require_member: bool,
    ) -> Project:
        """Make `new_owner` the owner; the previous owner becomes an editor.
        The API only hands a project to one of its members
        (`require_member`); the admin CLI may hand it to any active account."""
        project = await self._project(project_id)
        if new_owner.id == project.owner_id:
            raise ValidationFailed("that account already owns the project", code="already_owner")
        if require_member:
            # First: a non-member's account state is none of the caller's business.
            await self._member(project_id, new_owner.id)
        if not new_owner.is_active:
            raise ValidationFailed("that account is deactivated", code="inactive_user")
        await self._members.transfer(
            project_id, new_owner.id, previous_owner_id=project.owner_id, by=by
        )
        if self._notifier is not None:
            await self._notifier.role_changed(project_id, new_owner.id, ProjectRole.owner, by=by)
            await self._notifier.role_changed(project_id, project.owner_id, ProjectRole.editor, by=by)
        return await self._project(project_id)
