from __future__ import annotations

from functools import lru_cache

from fastapi import Depends, Request, Security
from fastapi.security import APIKeyCookie
from sqlalchemy.ext.asyncio import AsyncSession

from api.application.usage import UsageService
from api.infrastructure.db.figure_repository import SqlAlchemySourceFigureRepository
from api.infrastructure.db.digest_repository import SqlAlchemyDigestRepository
from api.infrastructure.db.usage_repository import SqlAlchemyUsageRepository
from api.application.access_requests import AccessRequestService
from api.application.accounts import AccountService
from api.application.auth import AuthService
from api.application.comments import CommentService
from api.application.files import FileService
from api.application.members import MemberWork, MembershipService
from api.application.notifications import NotificationService, Notifier
from api.application.outline import OutlineService
from api.application.outline_import import OutlineImportService
from api.application.revisions import RevisionRunner, RevisionService
from api.application.runs import RunService
from api.application.system import SystemService
from api.core.db import get_session, get_sessionmaker
from api.core.errors import Forbidden, Unauthorized
from api.core.settings import Settings, get_settings
from api.domain.models import User
from api.domain.ports import FileStorage, ModelCatalog
from api.infrastructure.db.access_request_repository import SqlAlchemyAccessRequestRepository
from api.infrastructure.db.account_token_repository import SqlAlchemyAccountTokenRepository
from api.infrastructure.db.comment_repository import SqlAlchemyCommentRepository
from api.infrastructure.db.file_repository import SqlAlchemyFileRepository
from api.infrastructure.db.member_repository import SqlAlchemyMemberRepository
from api.infrastructure.db.notification_repository import SqlAlchemyNotificationRepository
from api.infrastructure.db.outline_repository import SqlAlchemyOutlineRepository
from api.infrastructure.db.repositories import SqlAlchemyProjectRepository
from api.infrastructure.db.revision_repository import SqlAlchemyRevisionRepository
from api.infrastructure.db.run_artifact_repository import SqlAlchemyRunArtifactRepository
from api.infrastructure.db.run_repository import (
    SqlAlchemyRunEventRepository,
    SqlAlchemyRunRepository,
)
from api.infrastructure.db.source_repository import SqlAlchemySourceRepository
from api.infrastructure.db.user_repository import SqlAlchemyUserRepository
from api.infrastructure.llm.model_catalog import CachingModelCatalog, UrllibModelCatalog
from api.infrastructure.storage.s3 import S3FileStorage

# Requests with one of these methods carry no state-changing intent, so the
# CSRF header check below never applies to them (issue #96).
_CSRF_SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
_CSRF_HEADER_NAME = "x-requested-with"
_CSRF_HEADER_VALUE = "XMLHttpRequest"


def get_auth_service(
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> AuthService:
    return AuthService(SqlAlchemyUserRepository(session), settings)


# A real `fastapi.security` scheme (not a plain function dependency) so
# FastAPI's OpenAPI generator records `securitySchemes.cookieAuth` and marks
# every operation that depends on `current_user` as requiring it (issue
# #96's API contract). The cookie name is read from settings once at import
# time - it's effectively fixed per deployment (an env var set before the
# process starts), the same assumption `Settings()` itself already makes.
_cookie_scheme = APIKeyCookie(
    name=get_settings().auth_cookie_name, scheme_name="cookieAuth", auto_error=False
)


async def current_user(
    token: str | None = Security(_cookie_scheme),
    auth_service: AuthService = Depends(get_auth_service),
) -> User:
    if not token:
        raise Unauthorized("authentication required")
    return await auth_service.verify_token(token)


async def optional_user(
    token: str | None = Security(_cookie_scheme),
    auth_service: AuthService = Depends(get_auth_service),
) -> User | None:
    """The signed-in user on a public route (issue #348: accepting an invite as an existing
    account), or None without a valid session."""
    if not token:
        return None
    try:
        return await auth_service.verify_token(token)
    except Unauthorized:
        return None


async def require_csrf_header(request: Request) -> None:
    """Every non-GET/HEAD/OPTIONS `/api/v1` request must carry
    `X-Requested-With: XMLHttpRequest` (issue #96). A custom header can't be
    sent cross-origin without triggering a CORS preflight, and this API has
    no CORS middleware - so a foreign `<form>` POST relying on the ambient
    session cookie can never carry it, closing the CSRF hole `SameSite=Lax`
    alone leaves open for a plain top-level GET/POST navigation."""
    if request.method in _CSRF_SAFE_METHODS:
        return
    if request.headers.get(_CSRF_HEADER_NAME) != _CSRF_HEADER_VALUE:
        raise Forbidden("missing X-Requested-With header")


@lru_cache
def get_file_storage() -> FileStorage:
    return S3FileStorage(get_settings())


@lru_cache
def get_model_catalog() -> ModelCatalog:
    """A process-wide singleton (same pattern as `get_file_storage` above) so
    `CachingModelCatalog`'s ~5-minute cache is actually shared across requests instead of each
    getting a fresh, empty one from a per-request dependency."""
    return CachingModelCatalog(UrllibModelCatalog(get_settings()))


def get_system_service(
    catalog: ModelCatalog = Depends(get_model_catalog),
) -> SystemService:
    return SystemService(catalog)


def get_file_service(
    session: AsyncSession = Depends(get_session),
    storage: FileStorage = Depends(get_file_storage),
    settings: Settings = Depends(get_settings),
) -> FileService:
    repository = SqlAlchemyFileRepository(session)
    return FileService(repository=repository, storage=storage, settings=settings)


def get_outline_service(session: AsyncSession = Depends(get_session)) -> OutlineService:
    return OutlineService(
        outline_repository=SqlAlchemyOutlineRepository(session),
        project_repository=SqlAlchemyProjectRepository(session),
        run_repository=SqlAlchemyRunRepository(session),
        source_repository=SqlAlchemySourceRepository(session),
        comment_repository=SqlAlchemyCommentRepository(session),
    )


def get_outline_import_service(
    outline_service: OutlineService = Depends(get_outline_service),
    file_service: FileService = Depends(get_file_service),
    settings: Settings = Depends(get_settings),
) -> OutlineImportService:
    return OutlineImportService(outline_service, file_service, settings)


def get_notifier(
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> Notifier:
    """Writes in-app notifications where something happens (issue #383)."""
    return Notifier(SqlAlchemyNotificationRepository(session), settings)


def get_notification_service(
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
) -> NotificationService:
    return NotificationService(
        SqlAlchemyNotificationRepository(session), SqlAlchemyAccessRequestRepository(session), settings
    )


def get_comment_service(
    session: AsyncSession = Depends(get_session),
    notifier: Notifier = Depends(get_notifier),
) -> CommentService:
    return CommentService(
        comment_repository=SqlAlchemyCommentRepository(session),
        outline_repository=SqlAlchemyOutlineRepository(session),
        project_repository=SqlAlchemyProjectRepository(session),
        notifier=notifier,
    )


def get_run_service(
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
    catalog: ModelCatalog = Depends(get_model_catalog),
) -> RunService:
    return RunService(
        run_repository=SqlAlchemyRunRepository(session),
        run_event_repository=SqlAlchemyRunEventRepository(session),
        project_repository=SqlAlchemyProjectRepository(session),
        run_artifact_repository=SqlAlchemyRunArtifactRepository(session),
        file_repository=SqlAlchemyFileRepository(session),
        outline_repository=SqlAlchemyOutlineRepository(session),
        settings=settings,
        user_repository=SqlAlchemyUserRepository(session),
        model_catalog=catalog,
        digest_repository=SqlAlchemyDigestRepository(session),
        figure_repository=SqlAlchemySourceFigureRepository(session),
    )


@lru_cache
def get_revision_runner() -> RevisionRunner:
    """The process-wide revision job runner (issue #182): started and closed in
    the app lifespan; tests override this dependency."""
    return RevisionRunner(get_sessionmaker(), get_settings())


def get_revision_service(
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
    runner: RevisionRunner = Depends(get_revision_runner),
    run_service: RunService = Depends(get_run_service),
) -> RevisionService:
    return RevisionService(
        comment_repository=SqlAlchemyCommentRepository(session),
        outline_repository=SqlAlchemyOutlineRepository(session),
        project_repository=SqlAlchemyProjectRepository(session),
        run_repository=SqlAlchemyRunRepository(session),
        user_repository=SqlAlchemyUserRepository(session),
        revision_repository=SqlAlchemyRevisionRepository(session),
        run_service=run_service,
        runner=runner,
        settings=settings,
    )


def get_membership_service(
    session: AsyncSession = Depends(get_session),
    run_service: RunService = Depends(get_run_service),
    revision_service: RevisionService = Depends(get_revision_service),
    notifier: Notifier = Depends(get_notifier),
) -> MembershipService:
    return MembershipService(
        SqlAlchemyMemberRepository(session),
        SqlAlchemyProjectRepository(session),
        SqlAlchemyUserRepository(session),
        MemberWork(run_service, revision_service),
        notifier,
    )


def get_account_service(
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
    notifier: Notifier = Depends(get_notifier),
) -> AccountService:
    return AccountService(
        SqlAlchemyUserRepository(session),
        SqlAlchemyAccountTokenRepository(session),
        SqlAlchemyProjectRepository(session),
        SqlAlchemyMemberRepository(session),
        settings,
        notifier,
    )


def get_access_request_service(
    session: AsyncSession = Depends(get_session),
    settings: Settings = Depends(get_settings),
    accounts: AccountService = Depends(get_account_service),
) -> AccessRequestService:
    return AccessRequestService(
        SqlAlchemyAccessRequestRepository(session),
        SqlAlchemyUserRepository(session),
        accounts,
        settings,
    )


def get_usage_service(session: AsyncSession = Depends(get_session)) -> UsageService:
    return UsageService(SqlAlchemyUsageRepository(session))
