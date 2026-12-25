"""Access rules of the `/api/v1` routes (issue #341).

Every route declares exactly one rule as a dependency: `public`, `signed_in`,
or one of the factories below, which read the id in the path, find the project
it belongs to and apply the capability the route needs. `verify_access_rules`
checks every router `create_app` mounts: a route with no rule, with two, or
whose rule does not match the ids in its path stops the app from starting, so a new route
cannot forget its check. The rule of each operation is published as
`x-access` in the OpenAPI document.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import dataclass
from functools import lru_cache
from typing import Any, Literal

from fastapi import APIRouter, Depends
from fastapi.dependencies.models import Dependant
from fastapi.routing import APIRoute
from sqlalchemy.ext.asyncio import AsyncSession

from api.application.access import AccessService, Capability, ProjectAccess
from api.core.db import get_session
from api.core.errors import Forbidden
from api.core.settings import Settings, get_settings
from api.domain.models import User
from api.infrastructure.db.access_repository import SqlAlchemyAccessRepository
from api.presentation.deps import current_user

RuleKind = Literal["public", "user", "admin", "project", "run", "comment", "suggestion", "file"]
FileNeed = Literal["read", "uploader"]


@dataclass(frozen=True)
class AccessRule:
    kind: RuleKind
    need: str | None = None
    """The capability (`Capability` value), or for files `read`/`uploader`."""

    def __str__(self) -> str:
        return self.kind if self.need is None else f"{self.kind}:{self.need}"


_RULE_ATTR = "__access_rule__"


def _mark(dependency: Callable[..., Any], rule: AccessRule) -> Callable[..., Any]:
    setattr(dependency, _RULE_ATTR, rule)
    return dependency


def get_access_service(
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> AccessService:
    return AccessService(
        SqlAlchemyAccessRepository(session), observe=settings.project_access == "observe"
    )


async def _public() -> None:
    """No session needed (login, health, ready)."""


async def _signed_in(user: User = Depends(current_user)) -> User:
    """Any signed-in user; the route touches no project (or filters by user)."""
    return user


async def _admin(user: User = Depends(current_user)) -> User:
    """An administrator (issue #348: `users.is_admin`, granted only by the CLI)."""
    if not user.is_admin:
        raise Forbidden("only an administrator can do this", code="not_admin")
    return user


public = _mark(_public, AccessRule("public"))
signed_in = _mark(_signed_in, AccessRule("user"))
admin_only = _mark(_admin, AccessRule("admin"))


@lru_cache
def project_rule(capability: Capability) -> Callable[..., Any]:
    async def dependency(
        project_id: uuid.UUID,
        user: User = Depends(current_user),
        access: AccessService = Depends(get_access_service),
    ) -> ProjectAccess:
        return await access.project(user, project_id, capability)

    return _mark(dependency, AccessRule("project", capability.value))


@lru_cache
def run_rule(capability: Capability) -> Callable[..., Any]:
    async def dependency(
        run_id: uuid.UUID,
        user: User = Depends(current_user),
        access: AccessService = Depends(get_access_service),
    ) -> ProjectAccess:
        return await access.run(user, run_id, capability)

    return _mark(dependency, AccessRule("run", capability.value))


@lru_cache
def comment_rule(capability: Capability) -> Callable[..., Any]:
    async def dependency(
        comment_id: uuid.UUID,
        user: User = Depends(current_user),
        access: AccessService = Depends(get_access_service),
    ) -> ProjectAccess:
        return await access.comment(user, comment_id, capability)

    return _mark(dependency, AccessRule("comment", capability.value))


@lru_cache
def suggestion_rule(capability: Capability) -> Callable[..., Any]:
    async def dependency(
        suggestion_id: uuid.UUID,
        user: User = Depends(current_user),
        access: AccessService = Depends(get_access_service),
    ) -> ProjectAccess:
        return await access.suggestion(user, suggestion_id, capability)

    return _mark(dependency, AccessRule("suggestion", capability.value))


@lru_cache
def file_rule(need: FileNeed) -> Callable[..., Any]:
    async def dependency(
        file_id: uuid.UUID,
        user: User = Depends(current_user),
        access: AccessService = Depends(get_access_service),
    ) -> None:
        await access.file(user, file_id, uploader=need == "uploader")

    return _mark(dependency, AccessRule("file", need))


StillAllowed = Callable[[AsyncSession], Awaitable[bool]]


def still_reads(access: ProjectAccess) -> StillAllowed:
    """For a stream that outlives its request: whether `access`'s user can
    still read the project (a removed member's stream ends)."""

    async def check(session: AsyncSession) -> bool:
        if access.observe:
            return True
        return await SqlAlchemyAccessRepository(session).role(access.user_id, access.project_id) is not None

    return check


# The id in a path decides the rule a route must have: the first match wins.
_PATH_KINDS: tuple[tuple[str, RuleKind], ...] = (
    ("{project_id}", "project"),
    ("{run_id}", "run"),
    ("{comment_id}", "comment"),
    ("{suggestion_id}", "suggestion"),
    ("{file_id}", "file"),
)


# Ids in a path besides the one its rule reads: the route's service must look each up
# *within* the rule's project (e.g. `OutlineService._get_node`), and
# `tests/api/test_access.py` walks every route with another project's ids to prove it. A
# placeholder not listed here stops the app from starting until it is scoped and added.
SCOPED_BY_SERVICE = frozenset(
    {"node_id", "version_id", "source_id", "figure_id", "figure_key", "run_id", "user_id", "invite_id", "request_id",
     "notification_id", "entry_id"}
)
_PLACEHOLDER = re.compile(r"\{([^}]+)\}")


def _expected_kinds(path: str) -> set[RuleKind]:
    # The administrators' routes, and only they, need the admin rule.
    if path == "/admin" or path.startswith("/admin/"):
        return {"admin"}
    for placeholder, kind in _PATH_KINDS:
        if placeholder in path:
            return {kind}
    return {"public", "user"}


def _calls(dependant: Dependant) -> Iterator[Callable[..., Any]]:
    for sub in dependant.dependencies:
        if sub.call is not None:
            yield sub.call
        yield from _calls(sub)


def route_rule(route: APIRoute, *, public_mount: bool) -> AccessRule:
    """The route's one access rule; `RuntimeError` when it has none, several,
    one its path does not allow, or a public one on the guarded mount (and the
    other way round)."""
    calls = set(_calls(route.dependant))
    rules = {getattr(call, _RULE_ATTR) for call in calls if hasattr(call, _RULE_ATTR)}
    where = f"{','.join(sorted(route.methods))} {route.path}"
    if len(rules) != 1:
        raise RuntimeError(
            f"{where} declares {len(rules)} access rules ({', '.join(map(str, rules)) or 'none'}); "
            "every /api/v1 route needs exactly one (api.presentation.access)"
        )
    (rule,) = rules
    if rule.kind not in _expected_kinds(route.path):
        raise RuntimeError(
            f"{where} has the access rule {rule}, but its path needs a "
            f"{' or '.join(sorted(_expected_kinds(route.path)))} rule"
        )
    primary = "user_id" if rule.kind == "admin" else f"{rule.kind}_id"
    unscoped = set(_PLACEHOLDER.findall(route.path)) - SCOPED_BY_SERVICE - {primary}
    if unscoped:
        raise RuntimeError(
            f"{where}: path ids {sorted(unscoped)} are neither its rule's ({primary}) nor in "
            "SCOPED_BY_SERVICE (api.presentation.access)"
        )
    if (rule.kind == "public") != public_mount:
        raise RuntimeError(f"{where}: a public rule belongs on the public mount, and only there")
    return rule


_FORBIDDEN_RESPONSE = {
    "description": "The signed-in user's role in the project does not allow this "
    "(`code: role_forbidden`)."
}


_NOT_ADMIN_RESPONSE = {"description": "The signed-in user is not an administrator (`code: not_admin`)."}


def verify_access_rules(router: APIRouter, *, public_mount: bool) -> APIRouter:
    """Check the rule of every route of `router` (a leaf router, before it is
    mounted under `/api/v1`) and publish it as the operation's `x-access`.
    Returns the router, so mounting reads `include_router(verify_access_rules(r, ...))`."""
    for route in router.routes:
        if not isinstance(route, APIRoute):
            raise RuntimeError(f"{router.prefix or '/'}: only plain routes can be checked, got {route!r}")
        rule = route_rule(route, public_mount=public_mount)
        route.openapi_extra = {**(route.openapi_extra or {}), "x-access": str(rule)}
        if rule.kind == "admin":
            route.responses = {**route.responses, 403: _NOT_ADMIN_RESPONSE}
        elif rule.kind not in ("public", "user") and rule.need != Capability.read.value:
            route.responses = {**route.responses, 403: _FORBIDDEN_RESPONSE}
    return router
