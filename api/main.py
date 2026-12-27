from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import APIRouter, Depends, FastAPI
from fastapi.routing import APIRoute

from api.core.db import get_engine
from api.core.errors import install_error_handlers
from api.core.cache_headers import NoStoreMiddleware
from api.core.request_logging import RequestIdMiddleware, configure_request_logging
from api.core.settings import default_credentials_warning, get_settings
from api.presentation.access import verify_access_rules
from api.presentation.deps import current_user, get_revision_runner, require_csrf_header
from api.presentation.routers.sources import get_lookup_resolver
from engine.assemble.latex import pandoc_available
from api.presentation.routers import (
    access_requests,
    alt_texts,
    admin,
    auth,
    citations,
    comments,
    digests,
    figures,
    files,
    join,
    library,
    members,
    notifications,
    outline,
    projects,
    provenance,
    revisions,
    runs,
    search,
    sources,
    system,
    usage,
)

configure_request_logging()
logger = logging.getLogger("api")


@asynccontextmanager
async def lifespan(app: FastAPI):
    warning = default_credentials_warning(get_settings())
    if warning:
        logger.warning(warning)
    if not pandoc_available():
        # Issue #176: runs fall back to numbered references, previews answer 503.
        logger.warning("pandoc is not installed: citation styles cannot be rendered")
    # Issue #182: in-process copilot revisions. `start` fails the suggestions a
    # previous process left `running` and starts the sweeper; `aclose` cancels
    # the jobs (their suggestions become `interrupted`) and closes the LLM pool.
    runner = app.dependency_overrides.get(get_revision_runner, get_revision_runner)()
    await runner.start()
    try:
        yield
    finally:
        await runner.aclose()
        await get_lookup_resolver().aclose()
        await get_engine().dispose()


def _generate_unique_operation_id(route: APIRoute) -> str:
    """Stable, readable operationIds (`<tag>-<function_name>`) instead of
    FastAPI's default `<function_name>_<full_path>_<method>`, so generated
    clients (e.g. openapi-typescript) get short, stable method names."""
    tag = route.tags[0] if route.tags else "default"
    return f"{tag}-{route.name}"


def create_app() -> FastAPI:
    app = FastAPI(
        title="AutoGenBook API",
        version="0.1.0",
        generate_unique_id_function=_generate_unique_operation_id,
        description=(
            "HTTP API for AutoGenBook, served by this FastAPI app and reached "
            "through the nginx-fronted Docker Compose stack. Every route is "
            "mounted under /api/v1 and requires a session cookie (set by "
            "POST /api/v1/auth/login) except that route itself and the "
            "health/ready probes; there is no CORS middleware. Non-GET/HEAD/"
            "OPTIONS requests additionally require an "
            "'X-Requested-With: XMLHttpRequest' header or are rejected with "
            "403. Error responses use RFC 9457 problem details "
            "(application/problem+json); list endpoints return a "
            "{items, total, limit, offset} page envelope."
        ),
        lifespan=lifespan,
    )
    install_error_handlers(app)
    app.add_middleware(RequestIdMiddleware)
    app.add_middleware(NoStoreMiddleware)

    # An explicit "public" router (login, health, ready) beats a path
    # allowlist on the guarded one: a new route added to any of the routers
    # below is guarded by default, not accidentally public by omission
    # (issue #96's acceptance criteria - enforced for real by the
    # route-walk test in tests/api/test_auth.py). Still carries
    # `require_csrf_header` (unlike `current_user`): the CSRF rule is stated
    # unconditionally over all of `/api/v1`, and costs nothing here since
    # GET /health and GET /ready are safe methods it already no-ops for.
    public_router = APIRouter(
        prefix="/api/v1", dependencies=[Depends(require_csrf_header)]
    )
    # Issue #341: every route declares exactly one access rule matching its path, or the
    # app does not start (`verify_access_rules`, which also publishes it as `x-access`).
    for router in (auth.public_router, system.router, join.router, access_requests.router):
        public_router.include_router(verify_access_rules(router, public_mount=True))

    guarded_router = APIRouter(
        prefix="/api/v1",
        dependencies=[Depends(current_user), Depends(require_csrf_header)],
    )
    for router in (
        auth.router,
        admin.router,
        files.router,
        projects.router,
        sources.router,
        library.router,
        citations.router,
        figures.router,
        alt_texts.router,
        outline.router,
        provenance.router,
        digests.router,
        comments.router,
        revisions.router,
        runs.router,
        search.router,
        members.router,
        notifications.router,
        usage.router,
        system.guarded_router,
    ):
        guarded_router.include_router(verify_access_rules(router, public_mount=False))

    app.include_router(public_router)
    app.include_router(guarded_router)

    # Legacy aliases kept until the compose healthcheck (issue 02) moves to
    # /api/v1/ready; excluded from the OpenAPI schema so they don't leak as
    # a second documented surface.
    app.add_api_route(
        "/api/health", system.health, methods=["GET"], include_in_schema=False
    )
    app.add_api_route(
        "/api/ready", system.ready, methods=["GET"], include_in_schema=False
    )

    return app


app = create_app()
