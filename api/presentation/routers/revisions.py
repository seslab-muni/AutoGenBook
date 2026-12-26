from __future__ import annotations

import asyncio
import contextlib
import uuid
from typing import Union
from collections.abc import AsyncIterator, Awaitable, Callable

from fastapi import APIRouter, Depends, Request, status
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sse_starlette.sse import EventSourceResponse

from api.application.outline import OutlineService
from api.application.revisions import RevisionParamsData, RevisionService
from api.core.db import get_sessionmaker
from api.core.errors import ApiError
from api.domain.models import CommentStatus, NodeComment, User
from api.infrastructure.db.comment_repository import SqlAlchemyCommentRepository
from api.infrastructure.db.revision_repository import SqlAlchemyRevisionRepository
from api.application.access import AccessService, Capability, ProjectAccess
from api.presentation.access import StillAllowed, get_access_service, project_rule, still_reads, suggestion_rule
from api.presentation.deps import get_outline_service, get_revision_service
from api.presentation.routers.comments import to_schema as comment_to_schema
from api.presentation.routers.outline import to_schema as node_to_schema
from api.presentation.routers.outline import with_hash
from api.presentation.schemas.revisions import (
    ProofreadStarted,
    RevisionCreate,
    RevisionStarted,
    RunStarted,
    SuggestionAccept,
    SuggestionAccepted,
    SuggestionProgress,
    SuggestionStarted,
    SuggestionTerminal,
)
from api.presentation.schemas.comments import Comment
from api.presentation.schemas.runs import run_to_schema

router = APIRouter(tags=["revisions"])

_SSE_POLL_INTERVAL_S = 0.5
_SSE_EVENT_BATCH_LIMIT = 200


@router.post(
    "/projects/{project_id}/outline/{node_id}/revisions",
    response_model=RevisionStarted,
    status_code=status.HTTP_202_ACCEPTED,
)
async def create_revision(
    project_id: uuid.UUID,
    node_id: uuid.UUID,
    body: RevisionCreate,
    service: RevisionService = Depends(get_revision_service),
    access: ProjectAccess = Depends(project_rule(Capability.suggest)),
    access_service: AccessService = Depends(get_access_service),
) -> SuggestionStarted | RunStarted:
    """Start a copilot revision of a section (or a selected range of it).

    `verb: "revise"` -> 202 `{kind: "suggestion", suggestion}` with the new
    `running` suggestion card; follow it with `GET /suggestions/{id}/events/stream`
    (or the node's comment list). `verb: "rewrite"` -> 202 `{kind: "run", runId,
    run}`: it is a regenerate run, with the regenerate endpoint's 409s, and needs
    the `run` capability (issue #341)."""
    if body.verb == "rewrite":
        access.require(Capability.run)
    started = await service.start(
        project_id,
        node_id,
        access.user,
        verb=body.verb,
        scope=body.scope,
        anchor=body.anchor.model_dump() if body.anchor is not None else None,
        instruction=body.instruction,
        params=RevisionParamsData(
            more_proofs=body.params.more_proofs,
            more_examples=body.params.more_examples,
            more_rigorous=body.params.more_rigorous,
            shorter=body.params.shorter,
            longer=body.params.longer,
            cite_sources=body.params.cite_sources,
            fix_issue_ids=tuple(body.params.fix_issue_ids),
            address_comment_ids=tuple(body.params.address_comment_ids),
        ),
        thread_id=body.thread_id,
    )
    if started.kind == "run":
        assert started.run is not None
        return RunStarted(
            run_id=started.run.id,
            run=await run_to_schema(started.run, queue_position=await service.queue_position(started.run)),
        )
    assert started.suggestion is not None
    await _still_suggesting(access, access_service, service, [started.suggestion.id])
    return SuggestionStarted(suggestion=comment_to_schema(started.suggestion))


@router.post(
    "/projects/{project_id}/outline/{node_id}/proofread",
    response_model=ProofreadStarted,
    status_code=status.HTTP_202_ACCEPTED,
)
async def proofread_node(
    project_id: uuid.UUID,
    node_id: uuid.UUID,
    service: RevisionService = Depends(get_revision_service),
    access: ProjectAccess = Depends(project_rule(Capability.suggest)),
    access_service: AccessService = Depends(get_access_service),
) -> ProofreadStarted:
    """Proofread a section, or every section under a chapter: one `running`
    `proofread` suggestion per section that has text, is not being generated
    and has no revision running (409 `section_empty` when there is none - for a
    single section the specific reason - and 429 `too_many_proofreads` beyond
    `PROOFREAD_MAX_SECTIONS`). Follow each with `GET /suggestions/{id}/events/stream`."""
    created = await service.proofread_chapter(project_id, node_id, access.user)
    await _still_suggesting(access, access_service, service, [c.id for c in created])
    return ProofreadStarted(suggestions=[comment_to_schema(c) for c in created])


async def _still_suggesting(
    access: ProjectAccess,
    access_service: AccessService,
    service: RevisionService,
    suggestion_ids: list[uuid.UUID],
) -> None:
    """Re-check, after the suggestions exist, that their author may still ask for
    them (issue #341): a removal or downgrade that committed while this request
    ran cancelled whatever was running then, and this cancels what it missed."""
    try:
        await access_service.project(access.user, access.project_id, Capability.suggest)
    except ApiError:
        for suggestion_id in suggestion_ids:
            with contextlib.suppress(ApiError):
                await service.cancel(suggestion_id, access.user)
        raise


@router.post("/suggestions/{suggestion_id}/accept", response_model=SuggestionAccepted)
async def accept_suggestion(
    suggestion_id: uuid.UUID,
    body: SuggestionAccept | None = None,
    service: RevisionService = Depends(get_revision_service),
    outline: OutlineService = Depends(get_outline_service),
    access: ProjectAccess = Depends(suggestion_rule(Capability.accept_suggestions)),
) -> SuggestionAccepted:
    """Apply a `pending` suggestion to the section (409 `stale` when the text
    changed so that it no longer applies cleanly, 409 `not_pending`,
    `node_generating`, `run_active`). Settles the thread / issues it addressed
    and re-anchors the section's other cards, all in one transaction. A suggestion with no
    changes is accepted without touching the section; the issues and threads it settles are
    dismissed with the copilot's explanation as an authorless reply (issue #434)."""
    accepted = await service.accept(
        suggestion_id,
        access.user,
        hunk_indexes=body.hunk_indexes if body is not None else None,
        expected_content_hash=body.expected_content_hash if body is not None else None,
    )
    node = await outline.get(accepted.project_id, accepted.node_id)
    return SuggestionAccepted(
        suggestion=comment_to_schema(accepted), node=with_hash(node_to_schema(node), node)
    )


@router.post("/suggestions/{suggestion_id}/reject", response_model=Comment)
async def reject_suggestion(
    suggestion_id: uuid.UUID,
    service: RevisionService = Depends(get_revision_service),
    access: ProjectAccess = Depends(suggestion_rule(Capability.suggest)),
) -> Comment:
    return comment_to_schema(await service.reject(suggestion_id, access))


@router.post("/suggestions/{suggestion_id}/cancel", response_model=Comment)
async def cancel_suggestion(
    suggestion_id: uuid.UUID,
    service: RevisionService = Depends(get_revision_service),
    access: ProjectAccess = Depends(suggestion_rule(Capability.suggest)),
) -> Comment:
    """Cancel a `running` revision (author only). Idempotent for an already
    `cancelled` one."""
    return comment_to_schema(await service.cancel(suggestion_id, access.user))


def _terminal_name(row: NodeComment | None) -> str:
    if row is None or row.status == CommentStatus.CANCELLED:
        return "cancelled"
    if row.status == CommentStatus.FAILED:
        return "failed"
    return "done"


async def _stream_suggestion_events(
    suggestion_id: uuid.UUID,
    after_seq: int,
    is_disconnected: Callable[[], Awaitable[bool]],
    session_factory: async_sessionmaker[AsyncSession],
    poll_interval_s: float,
    still_allowed: StillAllowed | None = None,
) -> AsyncIterator[dict]:
    """Tail the suggestion's progress events from the database, then end with
    one terminal event once its status left `running`. Reads only the
    database, so it works on any replica and survives reconnects
    (`Last-Event-ID`). Ends early, with no terminal event, once
    `still_allowed` (checked every poll) says the reader lost access to the
    project (issue #341)."""
    while True:
        if await is_disconnected():
            return
        async with session_factory() as session:
            if still_allowed is not None and not await still_allowed(session):
                return
            # The row first, then the events: a job writes its last events
            # before it leaves `running`, so a terminal row seen here means all
            # of its events are visible to the read below - the terminal event
            # can never overtake the last progress events.
            row = await SqlAlchemyCommentRepository(session).get(suggestion_id)
            running = row is not None and row.status == CommentStatus.RUNNING
            events = await SqlAlchemyRevisionRepository(session).list_events(
                suggestion_id, after_seq, limit=_SSE_EVENT_BATCH_LIMIT
            )
            terminal = not running and len(events) < _SSE_EVENT_BATCH_LIMIT
        for event in events:
            after_seq = event.seq
            data = SuggestionProgress(
                seq=event.seq,
                ts=event.ts.isoformat(),
                stage=event.stage,
                level=event.level,
                message=event.message,
                payload=event.payload,
            )
            yield {"event": "progress", "id": str(event.seq), "data": data.model_dump_json(by_alias=True)}
        if terminal:
            data = SuggestionTerminal(
                status=row.status.value if row is not None else "cancelled",
                suggestion=comment_to_schema(row) if row is not None else None,
            )
            yield {
                "event": _terminal_name(row),
                "id": str(after_seq + 1),
                "data": data.model_dump_json(by_alias=True),
            }
            return
        await asyncio.sleep(poll_interval_s)


@router.get(
    "/suggestions/{suggestion_id}/events/stream",
    response_class=EventSourceResponse,
    responses={
        200: {
            "model": Union[SuggestionProgress, SuggestionTerminal],
            "description": (
                "`text/event-stream`. `event: progress` messages carry a "
                "`SuggestionProgress`; the last message is `event: done|failed|cancelled` "
                "carrying a `SuggestionTerminal`."
            ),
        }
    },
)
async def stream_suggestion_events(
    suggestion_id: uuid.UUID,
    request: Request,
    service: RevisionService = Depends(get_revision_service),
    session_factory: async_sessionmaker[AsyncSession] = Depends(get_sessionmaker),
    access: ProjectAccess = Depends(suggestion_rule(Capability.read)),
) -> EventSourceResponse:
    """Server-sent events of a revision: `progress` events (the engine's
    `retrieve` / `revise` / `diff` stages), then one terminal `done`
    (the suggestion is `pending`; also sent for an already accepted/rejected one),
    `failed` or `cancelled` event whose data carries the final suggestion.
    Same framing as the run-event stream: event `id` = `seq` (resume with
    `Last-Event-ID`), periodic keep-alive pings, the stream ends after the
    terminal event."""
    await service.get_suggestion(suggestion_id)  # 404 unless a live suggestion
    last_event_id = request.headers.get("last-event-id")
    after_seq = int(last_event_id) if last_event_id and last_event_id.isdigit() else 0
    return EventSourceResponse(
        _stream_suggestion_events(
            suggestion_id,
            after_seq,
            request.is_disconnected,
            session_factory,
            _SSE_POLL_INTERVAL_S,
            still_allowed=still_reads(access),
        )
    )
