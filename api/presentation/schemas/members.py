from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import ConfigDict, Field

from api.domain.models import ProjectRole
from api.presentation.schemas.common import BaseSchema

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


class MemberList(BaseSchema):
    """The owner first (absent only for a project without one), then the members, oldest first."""

    items: list[Member]


class MemberCreate(BaseSchema):
    model_config = ConfigDict(extra="forbid")

    email: str = Field(min_length=3, max_length=320)
    role: MemberRoleIn


class MemberUpdate(BaseSchema):
    model_config = ConfigDict(extra="forbid")

    role: MemberRoleIn


class OwnerTransfer(BaseSchema):
    model_config = ConfigDict(extra="forbid")

    # A current member of the project; the previous owner becomes an editor.
    user_id: uuid.UUID
