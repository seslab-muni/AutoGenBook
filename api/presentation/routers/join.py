"""The public end of one-time links (issue #348): `<origin>/app/join#<token>` posts the token
here. Behind nginx's login rate limit, per visitor (`app/nginx.conf.template`)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Response

from api.application.accounts import AccountService
from api.core.errors import ValidationFailed
from api.application.auth import AuthService
from api.core.settings import Settings, get_settings
from api.domain.models import AccountTokenKind, User
from api.presentation.access import public
from api.presentation.deps import get_account_service, get_auth_service, optional_user
from api.presentation.routers.auth import _set_session_cookie, _user_out
from api.presentation.schemas.accounts import Join, JoinInfo, JoinLookup, Joined

router = APIRouter(prefix="/join", tags=["join"], dependencies=[Depends(public)])


@router.post("/lookup", response_model=JoinInfo)
async def lookup_link(
    body: JoinLookup, service: AccountService = Depends(get_account_service)
) -> JoinInfo:
    """What a link is for. Every unusable link answers `404 link_invalid`."""
    info = await service.lookup(body.token)
    return JoinInfo(
        kind=info.kind.value,
        email=info.email,
        account_exists=info.account_exists,
        project_title=info.project_title,
        role=info.role,
    )


@router.post("", response_model=Joined)
async def use_link(
    body: Join,
    response: Response,
    service: AccountService = Depends(get_account_service),
    auth_service: AuthService = Depends(get_auth_service),
    settings: Settings = Depends(get_settings),
    signed_in: User | None = Depends(optional_user),
) -> Joined:
    """Use a link and sign in.

    A password link takes `{token, password}` (`422 password_too_short`). An invite takes
    `{token, displayName, password}` when its e-mail has no account (the account is created;
    `422 name_and_password_required`), or `{token}` from that account's own session (`409
    sign_in_required` otherwise); the caller joins the project with the invite's role."""
    info = await service.lookup(body.token)
    project_id = None
    if info.kind == AccountTokenKind.password:
        if body.password is None:
            raise ValidationFailed("a password is needed", code="password_required")
        user = await service.set_password(body.token, body.password)
    else:
        user, project_id = await service.accept_invite(
            body.token, signed_in=signed_in, display_name=body.display_name, password=body.password
        )
    _set_session_cookie(response, auth_service.issue_token(user), settings)
    return Joined(user=_user_out(user, settings), project_id=project_id)
