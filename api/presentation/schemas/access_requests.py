from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import ConfigDict, Field, field_validator

from api.domain.models import AccessRequestStatus
from api.presentation.schemas.accounts import Account, OneTimeLink
from api.presentation.schemas.common import BaseSchema, email_address, has_visible_word, single_line

# Issue #355: the longest name and note a request may carry (the public page's form says the same).
MAX_NAME_CHARS = 200
MAX_NOTE_CHARS = 500


class AccessRequestCreate(BaseSchema):
    """The public page's form. `website` is a trap: a person never sees it (it is hidden), a
    form-filling robot fills it in, and such a request is answered as always and dropped."""

    model_config = ConfigDict(extra="forbid")

    display_name: str = Field(min_length=1, max_length=MAX_NAME_CHARS)
    email: str = Field(min_length=3, max_length=320)
    note: str | None = Field(default=None, max_length=MAX_NOTE_CHARS)
    website: str | None = Field(default=None, max_length=200)

    @field_validator("display_name")
    @classmethod
    def _name(cls, value: str) -> str:
        name = single_line(value)
        if not has_visible_word(name):
            raise ValueError("a name is needed")
        return name

    @field_validator("email")
    @classmethod
    def _email(cls, value: str) -> str:
        # ASCII only: a look-alike letter would make a second "same" address (and the admitted
        # domains are ASCII anyway).
        if not value.isascii():
            raise ValueError("not an e-mail address")
        return email_address(single_line(value))

    @field_validator("note")
    @classmethod
    def _note(cls, value: str | None) -> str | None:
        return (single_line(value) or None) if value is not None else None


class AccessRequestOut(BaseSchema):
    """A request as administrators see it. Every text is plain text."""

    id: uuid.UUID
    email: str
    display_name: str
    note: str | None = None
    status: AccessRequestStatus
    created_at: datetime
    decided_at: datetime | None = None
    decided_by: uuid.UUID | None = None
    # The account an approval made (or found).
    user_id: uuid.UUID | None = None


class AccessRequestList(BaseSchema):
    """New requests first, then newest first; `newCount` is how many wait."""

    items: list[AccessRequestOut]
    new_count: int


class AccessRequestApproval(BaseSchema):
    """An approved request and its account. `link` sets the account's password, shown this once;
    null when the address had an account by then (`accountExisted`)."""

    request: AccessRequestOut
    account: Account
    link: OneTimeLink | None = None
    account_existed: bool


class AccessRequestsDeleted(BaseSchema):
    deleted: int
