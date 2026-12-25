from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import ConfigDict, Field, field_validator

from api.domain.models import ProjectRole
from api.presentation.schemas.common import BaseSchema, email_address

MemberRoleIn = Literal["editor", "reviewer", "reader"]


class Member(BaseSchema):
    """A person in the project: its owner (`role: owner`) or a member."""

    user_id: uuid.UUID
    email: str
    display_name: str
    role: ProjectRole
    # False for a deactivated account (it keeps its place until removed).
    is_active: bool
    # When they became a member; null for the owner.
    added_at: datetime | None = None


class InviteDomain(BaseSchema):
    """A domain whose addresses may be invited (issue #355): `domain` itself, and with
    `subdomains` every domain under it (`muni.cz` admits `fi.muni.cz`, not `evilmuni.cz`)."""

    domain: str
    subdomains: bool


class MemberList(BaseSchema):
    """The owner first, then the members, oldest first."""

    items: list[Member]
    # Issue #348: whether this deployment hands out invite links (`ACCOUNT_INVITES`); without
    # them the owner adds existing accounts directly.
    invites_enabled: bool = False
    # Issue #355: the domains invites are limited to (`ACCOUNT_EMAIL_DOMAINS`); empty = any
    # address. Adding an existing account is not limited.
    invite_domains: list[InviteDomain] = Field(default_factory=list)


class InviteCreate(BaseSchema):
    model_config = ConfigDict(extra="forbid")

    email: str = Field(min_length=3, max_length=320)
    role: MemberRoleIn

    @field_validator("email")
    @classmethod
    def _email(cls, value: str) -> str:
        return email_address(value)


class Invite(BaseSchema):
    """A pending invite: whom for, which role, until when."""

    id: uuid.UUID
    email: str
    role: ProjectRole
    created_at: datetime
    expires_at: datetime
    invited_by: uuid.UUID | None = None


class InviteList(BaseSchema):
    items: list[Invite]


class InviteLink(BaseSchema):
    """The link to hand over, `<origin>/app/join#<token>`: the token is shown this once."""

    invite: Invite
    token: str


class MemberCreate(BaseSchema):
    model_config = ConfigDict(extra="forbid")

    email: str = Field(min_length=3, max_length=320)
    role: MemberRoleIn

    @field_validator("email")
    @classmethod
    def _email(cls, value: str) -> str:
        return email_address(value)


class MemberUpdate(BaseSchema):
    model_config = ConfigDict(extra="forbid")

    role: MemberRoleIn


class OwnerTransfer(BaseSchema):
    model_config = ConfigDict(extra="forbid")

    # A current member of the project; the previous owner becomes an editor.
    user_id: uuid.UUID
