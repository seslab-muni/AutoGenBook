"""Who may do what in a project (issue #341).

One owner (`projects.owner_id`) and members with one of three roles. What a
role may do is `ROLE_CAPABILITIES`, held here and nowhere else: routes declare
the capability they need (`api.presentation.access`), services ask a
`ProjectAccess` for the finer cases (a reviewer resolving only their own
threads), and the API reports each role's capabilities to the app, which
never re-derives them.

A user who is not a member of a project learns nothing about it: every check
answers 404 with the same body as an id that does not exist. A member who
lacks a capability gets 403 `role_forbidden`.

`PROJECT_ACCESS=observe` computes and logs every decision ("access would
deny") but denies nothing, for a first deploy on a live database.
"""

from __future__ import annotations

import enum
import logging
import uuid
from dataclasses import dataclass, field

from api.core.errors import Forbidden, NotFound
from api.domain.models import ProjectRole, User
from api.domain.ports import AccessRepository

logger = logging.getLogger("api.access")


class Capability(str, enum.Enum):
    read = "read"
    """Everything a project shows: outline, text, comments, review, citations,
    figures, spec, search, runs and their events, finished exports, members."""
    comment = "comment"
    """Write comments and replies; edit and delete one's own."""
    resolve_own = "resolve_own"
    """Resolve or reopen the comment threads one started."""
    resolve = "resolve"
    """Resolve or reopen any comment thread."""
    dismiss_review = "dismiss_review"
    """Resolve, reopen or delete the reviewer's (and the copilot's) cards."""
    suggest = "suggest"
    """Ask the copilot for a revision or a proofread (on one's own key);
    withdraw or cancel one's own suggestion."""
    accept_suggestions = "accept_suggestions"
    """Accept or reject anyone's suggestion."""
    edit = "edit"
    """Change the text and the outline."""
    sources = "sources"
    """Add, change and remove sources and their figures."""
    run = "run"
    """Start runs: generate, regenerate, rewrite, outline proposals, retries,
    export builds."""
    cancel_runs = "cancel_runs"
    """Cancel any run of the project."""
    settings = "settings"
    """Change the project's settings."""
    duplicate = "duplicate"
    """Copy the project into a project of one's own."""
    share = "share"
    """Add members, change their roles, remove them."""
    delete = "delete"
    transfer = "transfer"
    """Hand the project to a member."""
    usage = "usage"
    """See what the project's runs and copilot requests consumed, per person (issue #364)."""


_READER = frozenset({Capability.read})
_REVIEWER = _READER | {Capability.comment, Capability.resolve_own, Capability.suggest}
_EDITOR = _REVIEWER | {
    Capability.resolve,
    Capability.dismiss_review,
    Capability.accept_suggestions,
    Capability.edit,
    Capability.sources,
    Capability.run,
    Capability.cancel_runs,
    Capability.settings,
    Capability.duplicate,
}
_OWNER = _EDITOR | {Capability.share, Capability.delete, Capability.transfer, Capability.usage}

ROLE_CAPABILITIES: dict[ProjectRole, frozenset[Capability]] = {
    ProjectRole.owner: _OWNER,
    ProjectRole.editor: _EDITOR,
    ProjectRole.reviewer: _REVIEWER,
    ProjectRole.reader: _READER,
}
ALL_CAPABILITIES = frozenset(Capability)

# What observe mode still refuses an outsider: what would outlive the switch back to
# `enforce` (a copy of the project is the copier's for good).
_LASTING = frozenset({Capability.duplicate})


def capabilities_of(role: ProjectRole | None, *, observe: bool) -> frozenset[Capability]:
    """What `role` may do; everything in observe mode (nothing is refused there)."""
    if observe:
        return ALL_CAPABILITIES
    return ROLE_CAPABILITIES[role] if role is not None else frozenset()


@dataclass(frozen=True)
class ProjectAccess:
    """A user's access to one project, as a route's rule found it."""

    project_id: uuid.UUID
    user: User
    role: ProjectRole | None
    """None only in observe mode, for a user who is not a member."""
    observe: bool = False
    _logged: set[Capability] = field(default_factory=set, compare=False, repr=False)

    @property
    def user_id(self) -> uuid.UUID:
        return self.user.id

    @property
    def capabilities(self) -> frozenset[Capability]:
        """What the user may do here; in observe mode, everything."""
        return capabilities_of(self.role, observe=self.observe)

    def has(self, capability: Capability) -> bool:
        """Whether the role grants `capability` (observe mode aside)."""
        return self.role is not None and capability in ROLE_CAPABILITIES[self.role]

    def can(self, capability: Capability) -> bool:
        """Whether the user may: the role's answer, or True in observe mode
        (logged once per capability when the role's answer is no)."""
        if self.has(capability):
            return True
        if self.observe:
            if capability not in self._logged:
                self._logged.add(capability)
                logger.warning(
                    "access would deny: user %s role %s capability %s project %s",
                    self.user_id,
                    self.role.value if self.role else "none",
                    capability.value,
                    self.project_id,
                )
            return True
        return False

    def require(self, capability: Capability) -> None:
        if not self.can(capability):
            raise Forbidden(
                f"a project {self.role.value if self.role else 'outsider'} cannot do this "
                f"({capability.value})",
                code="role_forbidden",
            )


class AccessService:
    """Resolves a user's role in the project an id belongs to and applies the
    capability a route needs."""

    def __init__(self, repository: AccessRepository, *, observe: bool) -> None:
        self._repository = repository
        self._observe = observe

    async def role(self, user_id: uuid.UUID, project_id: uuid.UUID) -> ProjectRole | None:
        """The user's role in the live project; None for a non-member or a
        project that does not exist."""
        return await self._repository.role(user_id, project_id)

    async def _decide(
        self,
        user: User,
        project_id: uuid.UUID | None,
        capability: Capability,
        not_found: str,
    ) -> ProjectAccess:
        role = await self._repository.role(user.id, project_id) if project_id is not None else None
        if role is None:
            exists = project_id is not None and await self._repository.project_exists(project_id)
            if not (self._observe and exists) or capability in _LASTING:
                raise NotFound(not_found)
            logger.warning(
                "access would deny: user %s is not a member of project %s (%s)",
                user.id,
                project_id,
                capability.value,
            )
        assert project_id is not None
        access = ProjectAccess(project_id=project_id, user=user, role=role, observe=self._observe)
        access.require(capability)
        return access

    async def project(self, user: User, project_id: uuid.UUID, capability: Capability) -> ProjectAccess:
        return await self._decide(user, project_id, capability, f"project {project_id} does not exist")

    async def run(self, user: User, run_id: uuid.UUID, capability: Capability) -> ProjectAccess:
        project_id = await self._repository.project_of_run(run_id)
        return await self._decide(user, project_id, capability, f"run {run_id} does not exist")

    async def comment(self, user: User, comment_id: uuid.UUID, capability: Capability) -> ProjectAccess:
        project_id = await self._repository.project_of_comment(comment_id)
        return await self._decide(user, project_id, capability, f"comment {comment_id} does not exist")

    async def suggestion(
        self, user: User, suggestion_id: uuid.UUID, capability: Capability
    ) -> ProjectAccess:
        project_id = await self._repository.project_of_comment(suggestion_id)
        return await self._decide(
            user, project_id, capability, f"suggestion {suggestion_id} does not exist"
        )

    async def file(self, user: User, file_id: uuid.UUID, *, uploader: bool) -> None:
        """A file may be read by whoever uploaded it and by everyone who can
        read a project holding it (a source, a run's artifact); only its
        uploader may delete it (`uploader`)."""
        not_found = f"file {file_id} not found"
        exists, uploaded_by = await self._repository.file_uploader(file_id)
        if not exists:
            raise NotFound(not_found)
        if uploaded_by == user.id:
            return
        readable = await self._repository.file_readable_through_project(user.id, file_id)
        if readable and not uploader:
            return
        if self._observe:
            logger.warning("access would deny: user %s file %s (%s)", user.id, file_id,
                           "uploader" if uploader else "read")
            return
        if readable:
            raise Forbidden("only the uploader can delete a file", code="not_uploader")
        raise NotFound(not_found)

    async def require_own_upload(self, user: User, file_id: uuid.UUID, *, not_found: str) -> None:
        """A request body naming an upload (a new source, an outline import)
        may only name one of the user's own; any other id answers like one that
        does not exist (`not_found`). Refused in observe mode too: an attached
        file stays readable through the project after the switch to `enforce`."""
        exists, uploaded_by = await self._repository.file_uploader(file_id)
        if exists and uploaded_by == user.id:
            return
        raise NotFound(not_found)
