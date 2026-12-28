from __future__ import annotations

import uuid
from datetime import datetime

from typing import Literal

from pydantic import ConfigDict, Field

from api.application.access import Capability
from api.domain.models import OutputFormat, ProjectRole, RunStatus, TargetAudience
from api.presentation.schemas.citations import CitationStyleId
from api.presentation.schemas.common import BaseSchema, NonBlankStr
from api.presentation.schemas.outline import OutlineTreeReplace
from api.presentation.schemas.sources import SourceCreate


# Issue #185: the languages the engine writes in (`engine.spec.language.
# LANGUAGE_NAMES`; `tests/api/test_project_language.py` keeps the two equal).
LanguageCode = Literal["cs", "sk", "en", "de", "pl", "fr", "es", "it", "pt", "nl", "hu", "uk"]


class ProjectCreate(BaseSchema):
    title: NonBlankStr
    # Issue #185: only `title` and `topic` are needed. Without `authors` the
    # creator's display name is used; without `language` the creator's last
    # project's, else the language `title`/`topic` are written in.
    subtitle: str = ""
    authors: list[NonBlankStr] = Field(default_factory=list)
    topic: NonBlankStr
    language: LanguageCode | None = None
    target_audience: TargetAudience = TargetAudience.GRADUATE
    # A first project is a preview: 15 pages run in minutes and do not need more sources than a
    # new author has attached. A textbook-sized budget is a choice, made in the settings.
    total_pages_budget: int = Field(default=15, ge=5, le=2000)
    equation_frequency_level: int = Field(default=4, ge=1, le=5)
    do_consider_outline: bool = True
    do_consider_previous_sections: bool = True
    output_format: OutputFormat = OutputFormat.MARKDOWN
    max_outline_levels: int = Field(default=3, ge=1, le=5)
    additional_requirements: str | None = None
    # Issue #128: `None`/omitted means "use the deployment's default" - resolved by
    # `ProjectService.create` (`AUTOGENBOOK_LLM_MODEL`, or the hardcoded fallback if that's also
    # unset), never left `None` on the stored row.
    llm_model: NonBlankStr | None = None
    # Issue #176: a style id from `GET /citation-styles` (aliases accepted and
    # stored canonical); omitted/null = the default for the book's language.
    citation_style: CitationStyleId | None = None
    # Issue #249: a second revision round for every major issue (longer runs).
    extended_reviews: bool = False
    # Issue #384: exports close with a statement of how AI was used (Czech or English).
    ai_statement: bool = False
    # Issue #449: a summary and key terms close each chapter, a glossary the book; on by default (#484).
    chapter_digests: bool = True
    # Wizard step 2: attach already-uploaded files as sources atomically with
    # project creation (issue #5). Has its own endpoints for later changes.
    sources: list[SourceCreate] | None = None
    # Wizard-only: author the outline atomically with the project (issue #6).
    # Popped off by the router before `ProjectService.create` sees the rest
    # of the payload - `ProjectService` itself only knows project metadata.
    outline: OutlineTreeReplace | None = None


class ProjectUpdate(BaseSchema):
    # `sources`/`outline` have their own endpoints (issues #5/#6); reject
    # them (and any other unknown key) with 422 instead of silently ignoring.
    model_config = ConfigDict(extra="forbid")

    title: NonBlankStr | None = None
    subtitle: str | None = None
    authors: list[NonBlankStr] | None = None
    topic: NonBlankStr | None = None
    target_audience: TargetAudience | None = None
    total_pages_budget: int | None = Field(default=None, ge=5, le=2000)
    equation_frequency_level: int | None = Field(default=None, ge=1, le=5)
    do_consider_outline: bool | None = None
    do_consider_previous_sections: bool | None = None
    output_format: OutputFormat | None = None
    max_outline_levels: int | None = Field(default=None, ge=1, le=5)
    additional_requirements: str | None = None
    llm_model: NonBlankStr | None = None
    language: LanguageCode | None = None
    # `null` clears it back to the language's default style.
    citation_style: CitationStyleId | None = None
    # `null` leaves it unchanged.
    extended_reviews: bool | None = None
    ai_statement: bool | None = None
    chapter_digests: bool | None = None


class ProjectPermissions(BaseSchema):
    """What the signed-in user may do in the project (issue #341), from their
    role (`api.application.access.ROLE_CAPABILITIES`); reading is implied.
    The app shows controls by these, never by re-deriving them from the role."""

    comment: bool
    resolve_own: bool
    resolve: bool
    dismiss_review: bool
    suggest: bool
    accept_suggestions: bool
    edit: bool
    sources: bool
    run: bool
    cancel_runs: bool
    settings: bool
    duplicate: bool
    share: bool
    delete: bool
    transfer: bool
    usage: bool

    @classmethod
    def of(cls, capabilities: frozenset[Capability]) -> "ProjectPermissions":
        return cls(**{name: Capability(name) in capabilities for name in cls.model_fields})


class Project(BaseSchema):
    id: uuid.UUID
    owner_id: uuid.UUID
    owner_name: str
    title: str
    subtitle: str
    authors: list[str]
    topic: str
    target_audience: TargetAudience
    total_pages_budget: int
    equation_frequency_level: int
    do_consider_outline: bool
    do_consider_previous_sections: bool
    output_format: OutputFormat
    max_outline_levels: int
    additional_requirements: str | None = None
    llm_model: str
    # Null only for a project from before issue #185 (the engine detects it).
    language: LanguageCode | None = None
    # Issue #176: null = the engine's default style for `language`.
    citation_style: str | None = None
    # Issue #249: "Extended reviews" - a second revision round of a section
    # whenever a major issue is still open after the first.
    extended_reviews: bool = False
    # Issue #384: exports close with a statement of how AI was used (Czech or English).
    ai_statement: bool = False
    # Issue #449: runs draft each chapter's summary and key terms, exports print them with a glossary.
    chapter_digests: bool = True
    # The sources themselves: `GET /projects/{id}/sources`.
    sources_count: int = 0
    last_run_id: uuid.UUID | None = None
    created_at: datetime
    updated_at: datetime
    # Issue #341: the signed-in user's role (null only under `PROJECT_ACCESS=observe`
    # for a project they are not in) and what it allows.
    my_role: ProjectRole | None
    can: ProjectPermissions


class LastRun(BaseSchema):
    """The project's last run as the projects hub shows it: status, when, and what it cost."""

    status: RunStatus
    queued_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    total_cost_usd: float | None


class ProjectSummary(BaseSchema):
    id: uuid.UUID
    owner_id: uuid.UUID
    owner_name: str
    title: str
    subtitle: str
    authors: list[str]
    topic: str
    target_audience: TargetAudience
    total_pages_budget: int
    sources_count: int
    outline_node_count: int
    last_run_id: uuid.UUID | None = None
    last_run: LastRun | None = None
    created_at: datetime
    updated_at: datetime
    my_role: ProjectRole | None
    can: ProjectPermissions
