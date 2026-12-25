from __future__ import annotations

import unicodedata
from typing import Annotated, Generic, TypeVar

from pydantic import AfterValidator, BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel

T = TypeVar("T")


class BaseSchema(BaseModel):
    """Base for API request/response models: camelCase on the wire, snake_case in Python."""

    model_config = ConfigDict(
        alias_generator=to_camel,
        populate_by_name=True,
        from_attributes=True,
    )


def _require_non_blank(value: str) -> str:
    if not value.strip():
        raise ValueError("must not be empty or blank")
    return value


# A required-in-spirit string field (`title`, `topic`, an author's name, ...)
# that must carry actual content - `min_length=1` alone still lets `" "`
# through, so a whitespace-only value is additionally rejected by the
# `AfterValidator` (issue #61: `title=""`/`authors=[""]` used to be accepted
# silently instead of a 422).
NonBlankStr = Annotated[str, Field(min_length=1), AfterValidator(_require_non_blank)]


class PageParams(BaseModel):
    limit: int = Field(default=50, ge=1, le=200)
    offset: int = Field(default=0, ge=0)


class Page(BaseSchema, Generic[T]):
    items: list[T]
    total: int
    limit: int
    offset: int


def email_address(value: str) -> str:
    """A trimmed, lower-cased e-mail address with a local part and a dotted domain (issue #348:
    accounts are created from it, by an administrator or from an invite)."""
    address = value.strip().lower()
    local, at, domain = address.partition("@")
    if not at or not local or "." not in domain.strip(".") or "@" in domain or any(c.isspace() for c in address):
        raise ValueError("not an e-mail address")
    return address


# Default-ignorable code points outside category Cf (Unicode's DerivedCoreProperties): they show
# as nothing, so text made of them looks blank and two "equal" names can differ (issue #355).
_INVISIBLE_RANGES = (
    (0x034F, 0x034F), (0x115F, 0x1160), (0x17B4, 0x17B5), (0x180B, 0x180F), (0x3164, 0x3164),
    (0xFE00, 0xFE0F), (0xFFA0, 0xFFA0), (0xFFF0, 0xFFF8), (0x1BCA0, 0x1BCA3), (0x1D173, 0x1D17A),
    (0xE0000, 0xE0FFF),
)


def _invisible(c: str) -> bool:
    code = ord(c)
    return unicodedata.category(c) == "Cf" or any(lo <= code <= hi for lo, hi in _INVISIBLE_RANGES)


def single_line(value: str) -> str:
    """One line of plain text from the public (issue #355): NFC, runs of whitespace as one
    space, trimmed; no control characters, line breaks, or invisible and format characters
    (zero-width spaces, joiners, bidirectional marks and overrides, fillers, tags)."""
    text = unicodedata.normalize("NFC", value)
    if any(c in "\r\n\u2028\u2029\x0b\x0c\x85" for c in text):
        raise ValueError("one line only")
    if any((unicodedata.category(c) in ("Cc", "Cs") and not c.isspace()) or _invisible(c) for c in text):
        raise ValueError("control or invisible characters are not allowed")
    return " ".join(text.split())


def has_visible_word(value: str) -> bool:
    """Whether a text has at least one letter or digit (not only blanks and symbols)."""
    return any(unicodedata.category(c)[0] in ("L", "N") for c in value)
