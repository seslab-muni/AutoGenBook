"""Accounts without mail (issue #348): administrators create and deactivate accounts and hand
out one-time links that set a password; the link's holder uses it on the public `/app/join` page.

A link is `<origin>/app/join#<token>`: the token travels in the URL fragment (never in a server
log or a `Referer`) and only its SHA-256 is stored. Every way a link can be unusable - unknown,
used, expired, revoked, its account deactivated - answers the same `link_invalid`, so a guess
learns nothing.
"""

from __future__ import annotations

import hashlib
import secrets
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from api.application.auth import AuthService
from api.application.members import member_role
from api.application.notifications import Notifier
from api.core.errors import Conflict, Forbidden, NotFound, ValidationFailed
from api.core.settings import Settings
from api.domain.email_domains import EmailDomainRule
from api.domain.models import AccountSummary, AccountToken, AccountTokenKind, ProjectRole, User
from api.domain.ports import (
    AccountTokenRepository,
    MemberRepository,
    ProjectRepository,
    UserRepository,
)

# The shortest password a link accepts (the CLI, used by administrators, sets its own).
MIN_PASSWORD_LENGTH = 10


def new_token() -> tuple[str, str]:
    """A fresh link token and the hash that is stored instead of it."""
    token = secrets.token_urlsafe(32)
    return token, token_hash(token)


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


@dataclass(frozen=True)
class IssuedLink:
    """What the caller hands over: the token (shown once, never stored) and until when it works."""

    token: str
    expires_at: datetime


@dataclass(frozen=True)
class LinkInfo:
    """What `/join/lookup` tells the link's holder."""

    kind: AccountTokenKind
    email: str
    account_exists: bool
    project_title: str | None = None
    role: ProjectRole | None = None


def link_invalid() -> NotFound:
    return NotFound("this link is not valid any more", code="link_invalid")


class AccountService:
    def __init__(
        self,
        users: UserRepository,
        tokens: AccountTokenRepository,
        projects: ProjectRepository,
        members: MemberRepository,
        settings: Settings,
        notifier: Notifier | None = None,
    ) -> None:
        self._notifier = notifier
        self._users = users
        self._tokens = tokens
        self._projects = projects
        self._members = members
        self._settings = settings

    @property
    def invites_enabled(self) -> bool:
        return self._settings.account_invites == "on"

    @property
    def invite_domains(self) -> EmailDomainRule:
        return self._settings.account_email_domains

    def _require_invites(self) -> None:
        if not self.invites_enabled:
            raise Forbidden("this deployment does not use invite links", code="invites_disabled")

    # ------------------------------------------------------------- administrators
    async def list(self) -> list[AccountSummary]:
        return await self._users.summaries()

    async def create(
        self, *, email: str, display_name: str, by: uuid.UUID, commit: bool = True
    ) -> tuple[User, IssuedLink]:
        """A new active account with no usable password, and a link that sets one, in one
        commit (`commit=False`: in the caller's)."""
        address = email.strip().lower()
        if await self._users.get_by_email(address) is not None:
            raise Conflict("an account with this e-mail exists", code="account_exists")
        now = datetime.now(timezone.utc)
        user = await self._users.add_new(
            commit=False,
            user=User(
                id=uuid.uuid4(),
                email=address,
                display_name=display_name.strip(),
                # A hash of a secret nobody keeps: no password works until the link sets one.
                password_hash=AuthService.hash_password(secrets.token_urlsafe(32)),
                is_active=True,
                password_changed_at=now,
                created_at=now,
                updated_at=now,
            ),
        )
        return user, await self._password_link(user, by=by, commit=commit)

    async def set_active(self, user_id: uuid.UUID, active: bool, *, by: uuid.UUID) -> User:
        """Deactivating ends the account's sessions at once (every request re-checks it) and
        its unused password links; projects it owns stay its own."""
        if user_id == by and not active:
            raise ValidationFailed("you cannot deactivate your own account", code="cannot_deactivate_self")
        await self._user(user_id)
        user = await self._users.set_active(user_id, active)
        if not active:
            await self._tokens.revoke_pending(kind=AccountTokenKind.password, user_id=user_id)
        return user

    async def password_link(self, user_id: uuid.UUID, *, by: uuid.UUID) -> IssuedLink:
        user = await self._user(user_id)
        if not user.is_active:
            raise ValidationFailed("reactivate the account first", code="inactive_user")
        return await self._password_link(user, by=by)

    async def _user(self, user_id: uuid.UUID) -> User:
        user = await self._users.get_by_id(user_id)
        if user is None:
            raise NotFound(f"user {user_id} does not exist", code="user_not_found")
        return user

    async def _password_link(self, user: User, *, by: uuid.UUID, commit: bool = True) -> IssuedLink:
        """A new link replaces the account's earlier unused ones."""
        await self._tokens.revoke_pending(kind=AccountTokenKind.password, user_id=user.id, commit=False)
        token, digest = new_token()
        expires = datetime.now(timezone.utc) + timedelta(hours=self._settings.password_link_ttl_h)
        await self._tokens.add(
            kind=AccountTokenKind.password,
            token_hash=digest,
            email=user.email,
            user_id=user.id,
            created_by=by,
            expires_at=expires,
            commit=commit,
        )
        return IssuedLink(token=token, expires_at=expires)

    # ------------------------------------------------------------- project owners
    async def invite(
        self, project_id: uuid.UUID, *, email: str, role: str | ProjectRole, by: uuid.UUID
    ) -> tuple[AccountToken, IssuedLink]:
        """A link that lets `email` join the project with `role`. The same answer whether or
        not that e-mail has an account; a new invite replaces the e-mail's pending one."""
        self._require_invites()
        role = member_role(role)
        address = email.strip().lower()
        if not self._settings.account_email_domains.admits(address):
            raise ValidationFailed(
                f"invites are only for addresses at {self._settings.account_email_domains}",
                code="email_domain_not_allowed",
            )
        project = await self._projects.get(project_id)
        if project is None:
            raise NotFound(f"project {project_id} does not exist")
        owner = await self._users.get_by_id(project.owner_id)
        if owner is not None and owner.email == address:
            raise ValidationFailed("that is the owner's own address", code="already_owner")
        await self._tokens.revoke_pending(
            kind=AccountTokenKind.invite, project_id=project_id, email=address, commit=False
        )
        token, digest = new_token()
        expires = datetime.now(timezone.utc) + timedelta(hours=self._settings.invite_ttl_h)
        invite = await self._tokens.add(
            kind=AccountTokenKind.invite,
            token_hash=digest,
            email=address,
            project_id=project_id,
            role=role,
            created_by=by,
            expires_at=expires,
        )
        return invite, IssuedLink(token=token, expires_at=expires)

    async def invites(self, project_id: uuid.UUID) -> list[AccountToken]:
        self._require_invites()
        return await self._tokens.pending_invites(project_id)

    async def revoke_invite(self, project_id: uuid.UUID, invite_id: uuid.UUID) -> None:
        self._require_invites()
        if not await self._tokens.revoke(invite_id, project_id=project_id):
            raise NotFound(f"invite {invite_id} does not exist", code="invite_not_found")

    # ------------------------------------------------------------- the link's holder
    async def _usable(self, token: str) -> AccountToken:
        link = await self._tokens.by_hash(token_hash(token))
        if (
            link is None
            or link.used_at is not None
            or link.revoked_at is not None
            or link.expires_at <= datetime.now(timezone.utc)
        ):
            raise link_invalid()
        return link

    async def lookup(self, token: str) -> LinkInfo:
        link = await self._usable(token)
        if link.kind == AccountTokenKind.password:
            user = await self._users.get_by_id(link.user_id) if link.user_id else None
            if user is None or not user.is_active:
                raise link_invalid()
            return LinkInfo(kind=link.kind, email=user.email, account_exists=True)
        project = await self._projects.get(link.project_id) if link.project_id else None
        if project is None or not self.invites_enabled:
            raise link_invalid()
        invited = await self._users.get_by_email(link.email)
        if invited is not None and not invited.is_active:
            raise link_invalid()
        return LinkInfo(
            kind=link.kind,
            email=link.email,
            account_exists=invited is not None,
            project_title=project.title,
            role=link.role,
        )

    async def set_password(self, token: str, password: str) -> User:
        """Use a password link: the account gets `password` and every other session of it ends."""
        link = await self._usable(token)
        if link.kind != AccountTokenKind.password or link.user_id is None:
            raise link_invalid()
        _check_password(password)
        user = await self._users.get_by_id(link.user_id)
        if user is None or not user.is_active:
            raise link_invalid()
        # Spent in the commit that sets the password: a failure in between keeps the link.
        if not await self._tokens.mark_used(link.id, commit=False):
            raise link_invalid()
        return await self._users.update_password(user.id, AuthService.hash_password(password))


    async def accept_invite(
        self,
        token: str,
        *,
        signed_in: User | None,
        display_name: str | None,
        password: str | None,
    ) -> tuple[User, uuid.UUID]:
        """Join the project an invite is for, with its role. An e-mail without an account gets
        one here (`display_name`, `password`); an existing account must be the signed-in one.
        Someone already in the project keeps their place. Returns the user and the project."""
        link = await self._usable(token)
        if link.kind != AccountTokenKind.invite or link.project_id is None or link.role is None:
            raise link_invalid()
        project = await self._projects.get(link.project_id)
        if project is None or not self.invites_enabled:
            raise link_invalid()
        user = await self._users.get_by_email(link.email)
        if user is not None and not user.is_active:
            raise link_invalid()
        if user is not None:
            if signed_in is None or signed_in.id != user.id:
                raise Conflict(
                    "sign in with the invited account first", code="sign_in_required"
                )
            if not await self._tokens.mark_used(link.id, commit=False):
                raise link_invalid()
        else:
            if not display_name or not display_name.strip() or password is None:
                raise ValidationFailed(
                    "a name and a password are needed", code="name_and_password_required"
                )
            _check_password(password)
            password_hash = AuthService.hash_password(password)  # before the row lock below
            if not await self._tokens.mark_used(link.id, commit=False):
                raise link_invalid()
            now = datetime.now(timezone.utc)
            user = await self._users.add_new(
                commit=False,
                user=User(
                    id=uuid.uuid4(),
                    email=link.email,
                    display_name=display_name.strip(),
                    password_hash=password_hash,
                    is_active=True,
                    password_changed_at=now,
                    created_at=now,
                    updated_at=now,
                ),
            )
        # One commit spends the link, creates the account and adds the membership: two
        # simultaneous uses cannot both succeed, and a failure leaves the link usable.
        if user.id != project.owner_id and await self._members.get(project.id, user.id) is None:
            await self._members.add(project.id, user.id, link.role, added_by=link.created_by)
            if self._notifier is not None:
                await self._notifier.invite_accepted(project, user, link.role)
        else:
            await self._tokens.commit()
        return user, project.id


def _check_password(password: str) -> None:
    if len(password) < MIN_PASSWORD_LENGTH:
        raise ValidationFailed(
            f"the password needs at least {MIN_PASSWORD_LENGTH} characters", code="password_too_short"
        )
