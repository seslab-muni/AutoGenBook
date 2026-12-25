from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import ConfigDict, Field, field_validator

from api.domain.models import ProjectRole
from api.presentation.schemas.auth import UserOut
from api.presentation.schemas.common import BaseSchema


class Account(BaseSchema):
    """An account as the accounts screen lists it (issue #348): never the LLM key."""

    id: uuid.UUID
    email: str
    display_name: str
    is_active: bool
    is_admin: bool
    has_llm_key: bool
    owned_projects: int
    created_at: datetime


class AccountList(BaseSchema):
    items: list[Account]


class AccountCreate(BaseSchema):
    model_config = ConfigDict(extra="forbid")

    email: str = Field(min_length=3, max_length=320)
    display_name: str = Field(min_length=1, max_length=200)

    @field_validator("email")
    @classmethod
    def _email(cls, value: str) -> str:
        local, at, domain = value.strip().partition("@")
        if not at or not local or "." not in domain or " " in value.strip():
            raise ValueError("not an e-mail address")
        return value.strip().lower()

    @field_validator("display_name")
    @classmethod
    def _name(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("a name is needed")
        return value.strip()


class AccountUpdate(BaseSchema):
    model_config = ConfigDict(extra="forbid")

    is_active: bool


class OneTimeLink(BaseSchema):
    """A link to hand over by hand: `<origin>/join#<token>`. The token is shown this once and
    never stored; it stops working at `expiresAt`, once used, or when replaced."""

    token: str
    expires_at: datetime


class CreatedAccount(BaseSchema):
    account: Account
    link: OneTimeLink


class JoinLookup(BaseSchema):
    model_config = ConfigDict(extra="forbid")

    token: str = Field(min_length=10, max_length=200)


class JoinInfo(BaseSchema):
    """What a link is for, told to whoever holds it."""

    kind: Literal["password", "invite"]
    email: str
    account_exists: bool
    project_title: str | None = None
    role: ProjectRole | None = None


class Join(BaseSchema):
    model_config = ConfigDict(extra="forbid")

    token: str = Field(min_length=10, max_length=200)
    password: str | None = Field(default=None, max_length=512)
    display_name: str | None = Field(default=None, min_length=1, max_length=200)

    @field_validator("display_name")
    @classmethod
    def _name(cls, value: str | None) -> str | None:
        if value is not None and not value.strip():
            raise ValueError("a name is needed")
        return value.strip() if value is not None else None


class Joined(BaseSchema):
    """Signed in (the session cookie is set); `projectId` when the link was an invite."""

    user: UserOut
    project_id: uuid.UUID | None = None
