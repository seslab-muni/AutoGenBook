"""Accounts without mail (issue #348): administrators create and deactivate accounts and hand
out one-time links that set a password; the link's holder uses it on the public `/join` page.

A link is `<origin>/join#<token>`: the token travels in the URL fragment (never in a server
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
from api.core.errors import Conflict, NotFound, ValidationFailed
from api.core.settings import Settings
from api.domain.models import AccountSummary, AccountToken, AccountTokenKind, ProjectRole, User
from api.domain.ports import AccountTokenRepository, ProjectRepository, UserRepository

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
        settings: Settings,
    ) -> None:
        self._users = users
        self._tokens = tokens
        self._projects = projects
        self._settings = settings

    # ------------------------------------------------------------- administrators
    async def list(self) -> list[AccountSummary]:
        return await self._users.summaries()

    async def create(self, *, email: str, display_name: str, by: uuid.UUID) -> tuple[User, IssuedLink]:
        """A new active account with no usable password, and a link that sets one."""
        address = email.strip().lower()
        if await self._users.get_by_email(address) is not None:
            raise Conflict("an account with this e-mail exists", code="account_exists")
        now = datetime.now(timezone.utc)
        user = await self._users.add_new(
            User(
                id=uuid.uuid4(),
                email=address,
                display_name=display_name.strip(),
                # A hash of a secret nobody keeps: no password works until the link sets one.
                password_hash=AuthService.hash_password(secrets.token_urlsafe(32)),
                is_active=True,
                password_changed_at=now,
                created_at=now,
                updated_at=now,
            )
        )
        return user, await self._password_link(user, by=by)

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

    async def _password_link(self, user: User, *, by: uuid.UUID) -> IssuedLink:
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
        )
        return IssuedLink(token=token, expires_at=expires)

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
        if project is None:
            raise link_invalid()
        return LinkInfo(
            kind=link.kind,
            email=link.email,
            account_exists=await self._users.get_by_email(link.email) is not None,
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


def _check_password(password: str) -> None:
    if len(password) < MIN_PASSWORD_LENGTH:
        raise ValidationFailed(
            f"the password needs at least {MIN_PASSWORD_LENGTH} characters", code="password_too_short"
        )
