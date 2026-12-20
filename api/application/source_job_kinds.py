"""Every source-job kind (`api.application.source_jobs`): the only place kinds
are registered. A handler whose `applies_to` is true is queued on upload, in
this order; the others are queued by other means (a migration)."""

from __future__ import annotations

from functools import lru_cache

from api.application.bibliography import BibliographyJob
from api.application.figure_job import FiguresJob
from api.application.locator_job import LocatorsJob
from api.application.source_jobs import SourceJobHandler, SourceJobRegistry

SOURCE_JOB_HANDLERS: tuple[SourceJobHandler, ...] = (BibliographyJob(), FiguresJob(), LocatorsJob())


@lru_cache
def default_registry() -> SourceJobRegistry:
    return SourceJobRegistry(SOURCE_JOB_HANDLERS)
