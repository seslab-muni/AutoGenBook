"""Which e-mail addresses may get an account through an invite or an access request (issue #355).

`ACCOUNT_EMAIL_DOMAINS` lists domains, separated by commas or spaces. A plain entry admits the
domain and every domain under it (`muni.cz` admits `x@muni.cz`, `x@mail.muni.cz` and
`x@fi.muni.cz`, not `x@evilmuni.cz` or `x@muni.cz.example.org`); an entry with a leading `=`
admits that domain only (`=muni.cz` does not admit `x@mail.muni.cz`). No entries admit every
address.

An address is compared as the app stores it (trimmed, lower-cased) and only an ASCII domain name
can match: a domain with a look-alike Unicode letter, an empty label or any other character than
letters, digits and hyphens never matches an entry, so the rule fails closed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# One DNS label: letters, digits and inner hyphens, at most 63 characters.
_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
_SEPARATORS = re.compile(r"[\s,]+")


@dataclass(frozen=True)
class AllowedDomain:
    """One entry: `domain`, and whether the domains under it are admitted too."""

    domain: str
    subdomains: bool

    def admits(self, labels: list[str]) -> bool:
        own = self.domain.split(".")
        if labels == own:
            return True
        return self.subdomains and len(labels) > len(own) and labels[-len(own) :] == own


def _labels(domain: str) -> list[str] | None:
    labels = domain.split(".")
    if len(labels) < 2 or not all(_LABEL.fullmatch(label) for label in labels):
        return None
    return labels


@dataclass(frozen=True)
class EmailDomainRule:
    entries: tuple[AllowedDomain, ...] = ()

    @classmethod
    def parse(cls, raw: str) -> "EmailDomainRule":
        """`ACCOUNT_EMAIL_DOMAINS`' value; `ValueError` names an entry that is not a domain."""
        entries: list[AllowedDomain] = []
        for item in _SEPARATORS.split(raw.strip().lower()):
            if not item:
                continue
            exact = item.startswith("=")
            domain = item[1:] if exact else item
            if _labels(domain) is None:
                raise ValueError(f"{item!r} is not a domain name (letters, digits, hyphens, dots)")
            entry = AllowedDomain(domain=domain, subdomains=not exact)
            if entry not in entries:
                entries.append(entry)
        return cls(tuple(entries))

    @property
    def restricted(self) -> bool:
        return bool(self.entries)

    def admits(self, address: str) -> bool:
        if not self.entries:
            return True
        _, at, domain = address.strip().lower().partition("@")
        labels = _labels(domain) if at else None
        return labels is not None and any(entry.admits(labels) for entry in self.entries)

    def __str__(self) -> str:
        return ", ".join(e.domain if e.subdomains else f"={e.domain}" for e in self.entries)
