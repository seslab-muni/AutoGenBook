"""`ACCOUNT_EMAIL_DOMAINS` (issue #355): which addresses may be invited or request access."""

from __future__ import annotations

import pytest

from api.core.settings import Settings
from api.domain.email_domains import EmailDomainRule

MUNI = EmailDomainRule.parse("muni.cz, mail.muni.cz")


@pytest.mark.parametrize(
    "address",
    ["x@muni.cz", "x@mail.muni.cz", "x@fi.muni.cz", "X.Y@MAIL.MUNI.CZ", "  x@muni.cz  ", "x@a-b.muni.cz"],
)
def test_the_domain_and_every_domain_under_it_are_admitted(address: str) -> None:
    assert MUNI.admits(address)


@pytest.mark.parametrize(
    "address",
    [
        "x@evilmuni.cz",
        "x@muni.cz.example.org",
        "x@muni.com",
        "x@cz",
        "x@.muni.cz",  # an empty label
        "x@fi..muni.cz",
        "x@muni.cz.",  # a trailing dot
        "x@munі.cz",  # Cyrillic i
        "x@xn--mun-ebb.cz",  # what that one encodes to
        "x@múni.cz",
        "x@ｍｕｎｉ.cz",  # full-width letters
        "x@muni.cz@evil.org",
        "muni.cz",
        "x@-muni.cz",
        "",
    ],
)
def test_anything_else_is_not(address: str) -> None:
    assert not MUNI.admits(address)


def test_a_leading_equals_sign_admits_that_domain_only() -> None:
    exact = EmailDomainRule.parse("=muni.cz =mail.muni.cz")
    assert exact.admits("x@muni.cz") and exact.admits("x@mail.muni.cz")
    assert not exact.admits("x@fi.muni.cz")
    assert str(exact) == "=muni.cz, =mail.muni.cz"


def test_no_entries_admit_every_address() -> None:
    for raw in ("", "  ", ", ,"):
        rule = EmailDomainRule.parse(raw)
        assert not rule.restricted
        assert rule.admits("anyone@example.org")


def test_entries_are_normalised_and_deduplicated() -> None:
    rule = EmailDomainRule.parse(" MUNI.cz,muni.cz\nmail.muni.cz ")
    assert str(rule) == "muni.cz, mail.muni.cz"


@pytest.mark.parametrize("raw", ["*.muni.cz", "@muni.cz", "muni", "munі.cz", "==muni.cz", "muni..cz", "-x.cz"])
def test_a_malformed_entry_stops_the_boot(raw: str, monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(ValueError):
        EmailDomainRule.parse(raw)
    monkeypatch.setenv("ACCOUNT_EMAIL_DOMAINS", raw)
    with pytest.raises(ValueError, match="ACCOUNT_EMAIL_DOMAINS"):
        Settings()


def test_the_setting_reads_a_comma_separated_list(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ACCOUNT_EMAIL_DOMAINS", "muni.cz, =mail.muni.cz")
    assert str(Settings().account_email_domains) == "muni.cz, =mail.muni.cz"
    monkeypatch.delenv("ACCOUNT_EMAIL_DOMAINS")
    assert not Settings().account_email_domains.restricted
