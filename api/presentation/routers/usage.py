"""Usage per person and per project (issue #364): what runs and copilot requests
consumed, from what is stored (`api.application.usage`)."""
from __future__ import annotations

import uuid
from datetime import datetime

from fastapi import APIRouter, Depends, Query

from api.application.access import Capability, ProjectAccess
from api.application.usage import UsageService
from api.core.errors import ValidationFailed
from api.domain.models import User
from api.presentation.access import project_rule, signed_in
from api.presentation.deps import get_usage_service
from api.presentation.schemas.usage import UsageReport

router = APIRouter(tags=["usage"])


def period(
    since: datetime | None = Query(default=None, description="Start of the period (inclusive)."),
    until: datetime | None = Query(default=None, description="End of the period (exclusive)."),
) -> tuple[datetime | None, datetime | None]:
    if since is not None and until is not None and until <= since:
        raise ValidationFailed("until must be after since")
    return since, until


@router.get("/usage", response_model=UsageReport)
async def my_usage(
    window: tuple[datetime | None, datetime | None] = Depends(period),
    user: User = Depends(signed_in),
    service: UsageService = Depends(get_usage_service),
) -> UsageReport:
    """What the signed-in user's runs and copilot requests consumed, per project."""
    since, until = window
    return UsageReport.of(await service.report(since=since, until=until, user_id=user.id))


@router.get("/projects/{project_id}/usage", response_model=UsageReport)
async def project_usage(
    project_id: uuid.UUID,
    window: tuple[datetime | None, datetime | None] = Depends(period),
    access: ProjectAccess = Depends(project_rule(Capability.usage)),
    service: UsageService = Depends(get_usage_service),
) -> UsageReport:
    """What the project's runs and copilot requests consumed, per person (the owner only)."""
    since, until = window
    return UsageReport.of(await service.report(since=since, until=until, project_id=project_id))
