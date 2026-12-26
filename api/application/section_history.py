"""The history of a section's text (issue #364).

**What is kept.** Every writer of a section's Markdown records the new text as a
`section_versions` row in the same transaction (`record_text`): a run's import
(`run`, its author whoever started the run), a person's save (`edit`), an accepted
suggestion (`suggestion`) and a restore (`restore`). The first time a section's
text changes after history began - or whenever the stored text is not the last
recorded one (a writer that records nothing, such as a duplicated project) - the
text it had is kept first as `earlier`, so nothing that was ever current is lost
(unless `SECTION_HISTORY_KEEP`, below, prunes it).

**Autosaves are coalesced.** An editor saves every few seconds; its saves form
one version per editing session: a save is folded into the latest version when
that one is an `edit` by the same person from the same editor instance (the
client's `editSession`; two tabs are two instances, so a tab's "Keep mine" never
folds away the other tab's text), its last save was less than `SESSION_IDLE` ago
and it started less than `SESSION_MAX` ago. A save without `editSession` is
never folded.

**What a run's review did** is not copied: the revision rounds the import already
stores (`node_review_rounds`, issue #310) give the draft the run wrote before its
review and the text after each kept round. `history_entries` lists them beside the
run's version (whose text is the last kept round's), so the draft can be compared
and restored too.

**How long.** `SECTION_HISTORY_KEEP` (`0`, the default: everything, for the
life of the section - a soft-deleted section keeps its history, an outline undo
brings it back). With `N > 0` each section keeps its `N` newest versions, and
always three more anchors: the version holding its current text, the newest
version a run wrote (so what the machine wrote can be restored after any number
of edits) and the text it had before the record began (`earlier`: the record of
its origin, issue #384). Older versions are **deleted for good** - the one place where
removing data is the point - right after a new version is written, in the same
transaction (`prune_history`), or for every section at once by
`python -m api.scripts.history prune` after `N` was lowered. A run's draft and
review rounds belong to its version: the replaced reviews' rounds of a run
whose version is gone are deleted with it; the live review's rounds stay (the
review overview shows them).

The engine's own version log (`engine.pipeline.state.VersionLog`) is not used: it
lives in a run's work directory, which is swept after `RUNS_RETENTION_DAYS`, and
exists for benchmarks.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from api.application.revision_apply import content_hash
from api.core.settings import get_settings
from api.domain.models import OutlineNode, ReviewRound, SectionVersion, VersionKind
from api.domain.ports import OutlineRepository

SESSION_IDLE = timedelta(minutes=10)
SESSION_MAX = timedelta(hours=1)


async def record_text(
    outline: OutlineRepository,
    node: OutlineNode,
    new_text: str,
    *,
    kind: VersionKind,
    author_id: uuid.UUID | None,
    run_id: uuid.UUID | None = None,
    suggestion_id: uuid.UUID | None = None,
    restored_from: str | None = None,
    edit_session: str | None = None,
    now: datetime | None = None,
    keep: int | None = None,
) -> None:
    """Record `new_text` as the section's newest version; `node` is the section as
    it was before the write. Then prune the section's history to `keep` versions
    (`SECTION_HISTORY_KEEP` when `None`). Flushes, never commits: call it inside
    the writer's transaction, before its commit."""
    await _record(
        outline, node, new_text, kind=kind, author_id=author_id, run_id=run_id,
        suggestion_id=suggestion_id, restored_from=restored_from, edit_session=edit_session, now=now,
    )
    keep = history_keep() if keep is None else keep
    if new_text != (node.content_markdown or ""):
        await prune_history(outline, node.id, new_text, keep)


async def prune_history(outline: OutlineRepository, node_id: uuid.UUID, current_text: str, keep: int) -> int:
    """Delete for good all but the `keep` newest versions of a section, the version
    holding `current_text` and its newest run version (`keep` 0: nothing). With
    them go the replaced (soft-deleted) review rounds of runs whose version went,
    and those of runs without any version (before history, or an import that left
    the text as it was) once they are older than every kept version; the live
    review's rounds always stay. Returns how many versions were deleted. Flushes,
    never commits."""
    if keep <= 0:
        return 0
    versions = await outline.list_versions(node_id)  # oldest first
    newest_first = list(reversed(versions))
    kept = {v.id for v in newest_first[:keep]}
    current = next((v for v in newest_first if v.content_markdown == current_text), None)
    if current is not None:
        kept.add(current.id)
    run = next((v for v in newest_first if v.kind == VersionKind.RUN), None)
    if run is not None:
        kept.add(run.id)
    # The text from before the record began stays too: without it a section whose first text
    # nobody recorded would read as written by people (issue #384, the record of its origin).
    earlier = next((v for v in versions if v.kind == VersionKind.EARLIER), None)
    if earlier is not None:
        kept.add(earlier.id)
    doomed = [v for v in versions if v.id not in kept]
    if not doomed:
        return 0
    await outline.delete_versions([v.id for v in doomed])
    kept_runs = {v.run_id for v in versions if v.id in kept and v.run_id is not None}
    await outline.delete_replaced_review_rounds(
        node_id,
        run_ids={v.run_id for v in doomed if v.run_id is not None} - kept_runs,
        older_than=min(v.created_at for v in versions if v.id in kept),
        keep_run_ids=kept_runs,
    )
    return len(doomed)


def history_keep() -> int:
    """`SECTION_HISTORY_KEEP`: versions kept per section (0: all)."""
    return get_settings().section_history_keep


async def _record(
    outline: OutlineRepository,
    node: OutlineNode,
    new_text: str,
    *,
    kind: VersionKind,
    author_id: uuid.UUID | None,
    run_id: uuid.UUID | None,
    suggestion_id: uuid.UUID | None,
    restored_from: str | None,
    edit_session: str | None,
    now: datetime | None,
) -> None:
    old_text = node.content_markdown or ""
    if new_text == old_text:
        return
    now = now or datetime.now(timezone.utc)
    latest = await outline.latest_version(node.id)
    if old_text and (latest is None or latest.content_markdown != old_text):
        # The text being replaced was never recorded: keep it first, strictly between the
        # latest version and this one, so the order never depends on a tie.
        tick = timedelta(microseconds=1)
        earlier_at = min(node.updated_at or now, now - tick)
        if latest is not None and earlier_at <= latest.created_at:
            earlier_at = min(latest.created_at + tick, now - tick)
        latest = _version(node, VersionKind.EARLIER, old_text, None, earlier_at)
        await outline.add_version(latest)
    if (
        kind == VersionKind.EDIT
        and latest is not None
        and latest.kind == VersionKind.EDIT
        and author_id is not None
        and latest.author_id == author_id
        and edit_session is not None
        and latest.edit_session == edit_session
        and now - latest.updated_at < SESSION_IDLE
        and now - latest.created_at < SESSION_MAX
    ):
        await outline.fold_into_version(latest.id, new_text, now)
        return
    version = _version(node, kind, new_text, author_id, now)
    version.run_id = run_id
    version.suggestion_id = suggestion_id
    version.restored_from = restored_from
    version.edit_session = edit_session if kind == VersionKind.EDIT else None
    await outline.add_version(version)


def _version(
    node: OutlineNode, kind: VersionKind, text: str, author_id: uuid.UUID | None, at: datetime
) -> SectionVersion:
    return SectionVersion(
        id=uuid.uuid4(),
        project_id=node.project_id,
        node_id=node.id,
        kind=kind,
        content_markdown=text,
        author_id=author_id,
        run_id=None,
        suggestion_id=None,
        restored_from=None,
        created_at=at,
        updated_at=at,
    )


@dataclass
class HistoryEntry:
    """One earlier text of a section as the history lists it: a recorded version
    (`id` is its uuid) or a text inside a run's review (`kind` `draft` - the run's
    text before its review, id `<round id>.before` - or `review` - the text after
    a kept round, id `<round id>.after`)."""

    id: str
    kind: str
    content_markdown: str
    author_id: uuid.UUID | None
    author_name: str | None
    run_id: uuid.UUID | None
    round: int | None
    restored_from: str | None
    created_at: datetime
    updated_at: datetime
    current: bool = False

    @property
    def content_hash(self) -> str:
        return content_hash(self.content_markdown)


def _from_version(version: SectionVersion) -> HistoryEntry:
    return HistoryEntry(
        id=str(version.id),
        kind=version.kind.value,
        content_markdown=version.content_markdown,
        author_id=version.author_id,
        author_name=version.author_name,
        run_id=version.run_id,
        round=None,
        restored_from=version.restored_from,
        created_at=version.created_at,
        updated_at=version.updated_at,
    )


def _round_entries(rounds: list[ReviewRound], run_version: SectionVersion | None) -> list[HistoryEntry]:
    """The draft and the kept rounds' texts of one run's review, oldest first,
    without a text equal to the run's own version (normally the last kept round).
    With the run's version they take its time (the same import wrote both), so
    they sort just before it."""
    if not rounds:
        return []
    author_id = run_version.author_id if run_version else None
    author_name = run_version.author_name if run_version else None
    final = run_version.content_markdown if run_version else None
    first = min(rounds, key=lambda r: r.round)
    at = run_version.created_at if run_version else None
    entries = [
        HistoryEntry(
            id=f"{first.id}.before",
            kind="draft",
            content_markdown=first.before_markdown,
            author_id=author_id,
            author_name=author_name,
            run_id=first.run_id,
            round=None,
            restored_from=None,
            created_at=at or first.created_at,
            updated_at=at or first.created_at,
        )
    ]
    for r in sorted(rounds, key=lambda r: r.round):
        if r.kept:
            entries.append(
                HistoryEntry(
                    id=f"{r.id}.after",
                    kind="review",
                    content_markdown=r.after_markdown,
                    author_id=author_id,
                    author_name=author_name,
                    run_id=r.run_id,
                    round=r.round,
                    restored_from=None,
                    created_at=at or r.created_at,
                    updated_at=at or r.created_at,
                )
            )
    return [entry for entry in entries if entry.content_markdown and entry.content_markdown != final]


async def history_entries(outline: OutlineRepository, node: OutlineNode) -> list[HistoryEntry]:
    """The section's history, newest first: its recorded versions with, just
    before each run's version, the draft and review rounds of that run. The entry
    whose text is the section's current text, newest of them, is `current`."""
    versions = await outline.list_versions(node.id)
    rounds = await outline.list_all_review_rounds(node.id)
    by_run: dict[uuid.UUID | None, list[ReviewRound]] = {}
    for r in rounds:
        by_run.setdefault(r.run_id, []).append(r)
    entries: list[HistoryEntry] = []
    placed: set[uuid.UUID | None] = set()
    for version in versions:
        if version.kind == VersionKind.RUN and version.run_id in by_run and version.run_id not in placed:
            entries.extend(_round_entries(by_run[version.run_id], version))
            placed.add(version.run_id)
        entries.append(_from_version(version))
    # Reviews of runs imported before history began: by time, among the rest.
    for run_id, run_rounds in by_run.items():
        if run_id not in placed:
            entries.extend(_round_entries(run_rounds, None))
    entries.sort(key=lambda e: e.created_at)  # stable: a run's rounds stay before its version
    current = node.content_markdown or ""
    for entry in reversed(entries):
        if entry.content_markdown == current:
            entry.current = True
            break
    entries.reverse()
    return entries


async def history_entry(
    outline: OutlineRepository, node: OutlineNode, entry_id: str
) -> HistoryEntry | None:
    for entry in await history_entries(outline, node):
        if entry.id == entry_id:
            return entry
    return None
