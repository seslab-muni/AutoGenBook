"""The public page's "request access" form (issue #355). Behind its own nginx rate limit per
visitor and a small body limit (`app/nginx.conf.template`); its access log line names neither
the query string nor the referrer, and nothing here logs what was sent."""

from __future__ import annotations

import asyncio
import logging
import time

from fastapi import APIRouter, Depends, Request, Response, status
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from api.application.access_requests import AccessRequestService, source_key
from api.core.db import get_session
from api.core.errors import ServiceUnavailable
from api.core.settings import Settings, get_settings
from api.presentation.access import public
from api.presentation.deps import get_access_request_service
from api.presentation.schemas.access_requests import AccessRequestCreate

router = APIRouter(prefix="/access-requests", tags=["access-requests"], dependencies=[Depends(public)])
logger = logging.getLogger(__name__)

# Every answer takes at least this long, so how long one took does not tell a stored request
# from a refused one (an existing account, a waiting request).
ANSWER_AFTER_S = 0.4


@router.post("", status_code=status.HTTP_202_ACCEPTED, response_class=Response)
async def request_access(
    body: AccessRequestCreate,
    request: Request,
    service: AccessRequestService = Depends(get_access_request_service),
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> Response:
    """Ask for an account: `{displayName, email, note?}`. `202` with no body **whatever happens**
    - stored, the address already waiting, outside `ACCOUNT_EMAIL_DOMAINS`, an account with it,
    requests off, too many waiting - so it tells nobody who has an account or who asked. `422`
    only for a malformed body (its errors never echo what was sent)."""
    started = time.monotonic()
    # nginx sets X-Real-IP to the visitor it saw (the API is reachable only through it).
    sender = request.headers.get("x-real-ip") or (request.client.host if request.client else None)
    try:
        await service.submit(
            email=body.email,
            display_name=body.display_name,
            note=body.note,
            trap=body.website,
            source=source_key(sender, settings.auth_jwt_secret),
        )
    except SQLAlchemyError as error:
        # The error's text carries the statement's parameters (the address): only its class.
        logger.error("access request not stored: %s", type(error).__name__)
        raise ServiceUnavailable("try again later", code="unavailable") from None
    finally:
        # Back to the pool before the wait below: a waiting answer must not hold a connection.
        await session.close()
    await asyncio.sleep(max(0.0, ANSWER_AFTER_S - (time.monotonic() - started)))
    return Response(status_code=status.HTTP_202_ACCEPTED)
