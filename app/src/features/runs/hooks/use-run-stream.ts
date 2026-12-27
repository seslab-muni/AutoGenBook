import { digestKeys } from '@/api/queries/digests';
import { useEffect } from 'react';
import { useQuery, useQueryClient, type QueryClient } from '@tanstack/react-query';
import { toast } from 'sonner';

import { subscribeRunEvents } from '@/api/sse';
import { projectKeys, runKeys } from '@/api/queries/keys';
import { runs } from '@/api/queries/runs';
import type { Run, RunEvent } from '@/api/types';
import { useUiStore } from '@/stores/ui-store';

/**
 * One real subscription per `runId`, shared by every `useRunStream` caller
 * (run detail page, `useProjectRuns`'s app-wide safety net) —
 * ref-counted so mounting the same run in multiple places never opens more
 * than one SSE connection, and the underlying connection survives as long
 * as at least one consumer is mounted.
 */
interface StreamRegistryEntry {
  refCount: number;
  unsubscribe: () => void;
}

/**
 * How often, at most, landed sections refresh what shows them (issue #255): a run whose sections
 * land in quick succession (parallel drafting, a resumed run, the CI's fake CLI) refetched the
 * artifacts, the outline and the project row once per section and ran past the API's rate limit
 * (10 requests a second): a refresh is about a dozen requests (one per artifact kind among them).
 */
export const SECTION_REFRESH_MS = 2_000;

/**
 * The refresh after a section event: at once when none ran in the last `SECTION_REFRESH_MS`, else
 * once at the end of that window for every section that landed meanwhile. `cancel` drops a pending
 * one (the run ended: `invalidateForDone` refreshes everything).
 */
function sectionRefresher(
  queryClient: QueryClient,
  runId: string,
  projectId: string | undefined,
): { request: () => void; cancel: () => void } {
  let last = -Infinity;
  let timer: ReturnType<typeof setTimeout> | undefined;
  const refresh = () => {
    timer = undefined;
    last = Date.now();
    void queryClient.invalidateQueries({ queryKey: runKeys.artifacts(runId) });
    if (projectId) {
      // The outline and the project row, not every query of the project. Not the chapter digests:
      // a run drafts them after its last section and its end refreshes them, so a chapter's
      // "changed since" mark too shows only then (issue #484: one request fewer per refresh, and
      // nginx's limit is per address).
      const digestsAt = projectKeys.outline(projectId).length;
      const digestsSegment = digestKeys.all(projectId)[digestsAt];
      void queryClient.invalidateQueries({
        queryKey: projectKeys.outline(projectId),
        predicate: (query) => query.queryKey[digestsAt] !== digestsSegment,
      });
      void queryClient.invalidateQueries({ queryKey: projectKeys.detail(projectId), exact: true });
      // A run's text and verdicts move the overview's citation counts (issue #386, A3b).
      void queryClient.invalidateQueries({ queryKey: projectKeys.review(projectId), exact: true });
    }
  };
  return {
    request: () => {
      if (timer !== undefined) return;
      const wait = last + SECTION_REFRESH_MS - Date.now();
      if (wait <= 0) refresh();
      else timer = setTimeout(refresh, wait);
    },
    cancel: () => {
      clearTimeout(timer);
      timer = undefined;
    },
  };
}

const registry = new Map<string, StreamRegistryEntry>();

function appendLiveEvent(queryClient: QueryClient, runId: string, event: RunEvent): void {
  queryClient.setQueryData<RunEvent[]>(runKeys.liveEvents(runId), (prev = []) => {
    if (prev.some((existing) => existing.seq === event.seq)) return prev;
    return [...prev, event].sort((a, b) => a.seq - b.seq);
  });
}

function rememberSectionNode(queryClient: QueryClient, runId: string, event: RunEvent): void {
  // The worker (api/infrastructure/cli/subprocess_runner.py) emits `"section"`
  // events with a `nodeKey` payload field (matching `OutlineNode.cliKey`) -
  // `nodeId`/`cliKey` are never actually sent by the real API, so reading
  // only those left `sectionNodeIds` permanently empty and `outline-pane.tsx`
  // marked every leaf as still generating. Keep reading `nodeId`/`cliKey` too
  // since it costs nothing, in case either is ever added later.
  const payload = event.payload as
    { nodeKey?: unknown; nodeId?: unknown; cliKey?: unknown } | null | undefined;
  const nodeKey = typeof payload?.nodeKey === 'string' ? payload.nodeKey : undefined;
  const nodeId = typeof payload?.nodeId === 'string' ? payload.nodeId : undefined;
  const cliKey = typeof payload?.cliKey === 'string' ? payload.cliKey : undefined;
  if (!nodeKey && !nodeId && !cliKey) return;
  queryClient.setQueryData<string[]>(runKeys.sectionNodeIds(runId), (prev = []) => {
    const next = new Set(prev);
    if (nodeKey) next.add(nodeKey);
    if (nodeId) next.add(nodeId);
    if (cliKey) next.add(cliKey);
    return [...next];
  });
}

/** What a failed run's toast tells the user to do next - the toast carries the API's
 * user-facing `error` message only, never the original CLI/exception text
 * (`errorDetail`), which lives on the run detail page. */
export const FAILED_RUN_TOAST_HINT = 'Check the run details for the full error.';
/** A failure the starter fixes in their account settings names them (`api/application/runs.py`'s
 * key messages, `run_errors.OWN_KEY_HINT`). */
const ACCOUNT_SETTINGS = /\byour account settings\b[^()]*$/i;
/** A failure message needs longer than sonner's 4 s default to actually be read. */
const FAILED_RUN_TOAST_DURATION_MS = 12_000;

function outcomeToast(run: Run): void {
  const tokens = run.totalTokens != null ? `${run.totalTokens.toLocaleString()} tokens` : null;
  const cost = run.totalCostUsd != null ? `$${run.totalCostUsd.toFixed(2)}` : null;
  const stats = [tokens, cost].filter(Boolean).join(' · ');
  const description = stats.length > 0 ? stats : undefined;

  if (run.status === 'succeeded') {
    toast.success('Run succeeded', description ? { description } : undefined);
  } else if (run.status === 'failed') {
    toast.error(run.error ?? 'Run failed', {
      description: description ? `${FAILED_RUN_TOAST_HINT} ${description}` : FAILED_RUN_TOAST_HINT,
      duration: FAILED_RUN_TOAST_DURATION_MS,
      // The starter's own key is missing or was rejected (issue #481): the way out is theirs.
      ...(run.error && ACCOUNT_SETTINGS.test(run.error)
        ? {
            action: {
              label: 'Account settings',
              onClick: () => useUiStore.getState().openModal('account'),
            },
          }
        : {}),
    });
  } else if (run.status === 'cancelled') {
    toast.info('Run cancelled', description ? { description } : undefined);
  }
}

function invalidateForDone(
  queryClient: QueryClient,
  runId: string,
  projectId: string | undefined,
): void {
  void queryClient.invalidateQueries({ queryKey: runKeys.detail(runId) });
  void queryClient.invalidateQueries({ queryKey: runKeys.artifacts(runId) });
  // The hub's cards show each project's last run from the list (issue #327).
  void queryClient.invalidateQueries({ queryKey: projectKeys.lists() });
  if (projectId) {
    void queryClient.invalidateQueries({ queryKey: projectKeys.runs(projectId) });
    void queryClient.invalidateQueries({ queryKey: projectKeys.outline(projectId) });
    void queryClient.invalidateQueries({ queryKey: projectKeys.sources(projectId) });
    // The figures' text alternatives an `alt_text` run drafted (issue #459: the pictures' alt).
    void queryClient.invalidateQueries({ queryKey: projectKeys.figures(projectId) });
    // The review cards and the citations of the new text; the project row on its own (`exact`), not
    // every query under it again (issue #255).
    void queryClient.invalidateQueries({ queryKey: projectKeys.comments(projectId) });
    void queryClient.invalidateQueries({ queryKey: projectKeys.citations(projectId) });
    // How the text came to be: what the run drafted (sections, chapter digests).
    void queryClient.invalidateQueries({ queryKey: projectKeys.provenance(projectId) });
    void queryClient.invalidateQueries({ queryKey: projectKeys.detail(projectId), exact: true });
  }
}

/**
 * Starts following `runId` right away (invalidating the outline and showing the outcome toast when it
 * ends) without waiting for a run-list poll to notice it: a short run - a Rewrite of one section - can
 * start and finish between two polls and would otherwise never be followed. Safe to call for a run
 * something else is already following (the connection is shared).
 */
export function trackRun(
  runId: string,
  queryClient: QueryClient,
  projectId: string | undefined,
): () => void {
  return acquire(runId, queryClient, projectId);
}

function acquire(
  runId: string,
  queryClient: QueryClient,
  projectId: string | undefined,
): () => void {
  const existing = registry.get(runId);
  if (existing) {
    existing.refCount += 1;
    return () => release(runId);
  }

  const cached = queryClient.getQueryData<RunEvent[]>(runKeys.liveEvents(runId));
  const lastEventId = cached && cached.length > 0 ? cached[cached.length - 1]?.seq : undefined;

  const sections = sectionRefresher(queryClient, runId, projectId);
  const unsubscribeEvents = subscribeRunEvents(runId, {
    ...(lastEventId !== undefined ? { lastEventId } : {}),
    onEvent: (event: RunEvent) => {
      appendLiveEvent(queryClient, runId, event);
      // Checked on the event's own `stage`, not the transport-level `name`
      // SSE hands back (`name` is always `'log'` on the polling fallback -
      // see `sse.ts`'s `pollOnce` - even though the underlying `RunEvent`
      // still carries `stage: 'section'`), so a section landing while the
      // stream has fallen back to polling still refreshes the artifacts
      // list live instead of only once the run finishes (issue #129).
      if (event.stage === 'section') {
        rememberSectionNode(queryClient, runId, event);
        sections.request();
      }
    },
    onDone: (event: RunEvent) => {
      appendLiveEvent(queryClient, runId, event);
      sections.cancel();
      invalidateForDone(queryClient, runId, projectId);
      void queryClient
        .fetchQuery(runs.detail(runId))
        .then(outcomeToast)
        .catch(() => undefined);
      // The stream has ended itself: a later caller for this run must not find a dead entry.
      registry.delete(runId);
    },
  });

  const unsubscribe = () => {
    sections.cancel();
    unsubscribeEvents();
  };
  registry.set(runId, { refCount: 1, unsubscribe });
  return () => release(runId);
}

function release(runId: string): void {
  const entry = registry.get(runId);
  if (!entry) return;
  entry.refCount -= 1;
  if (entry.refCount <= 0) {
    entry.unsubscribe();
    registry.delete(runId);
  }
}

const TERMINAL_STATUSES = new Set<Run['status']>(['succeeded', 'failed', 'cancelled']);

export interface UseRunStreamResult {
  /** Every event seen over this run's stream so far, deduped by `seq` and sorted ascending. */
  events: RunEvent[];
  /** Node/cli keys a `section` event has arrived for during this run — empty until the first one lands. */
  sectionNodeIds: Set<string>;
}

const EMPTY_EVENTS: RunEvent[] = [];
const EMPTY_SECTION_IDS: string[] = [];

/**
 * Subscribes to `runId`'s live progress (SSE, falling back to polling — see
 * `subscribeRunEvents`) and mirrors it into shared query-cache state so every
 * caller observing the same run (the run detail page,
 * `useProjectRuns`'s header/outline wiring) sees the same deduped event log
 * without opening more than one connection. No-ops (returns empty state)
 * when `runId` is undefined or already cached as terminal.
 */
export function useRunStream(
  runId: string | undefined,
  projectId: string | undefined,
): UseRunStreamResult {
  const queryClient = useQueryClient();

  const eventsQuery = useQuery<RunEvent[]>({
    queryKey: runId ? runKeys.liveEvents(runId) : ['runs', 'liveEvents', 'none'],
    queryFn: () => Promise.resolve(EMPTY_EVENTS),
    enabled: false,
    initialData: EMPTY_EVENTS,
    staleTime: Infinity,
  });

  const sectionNodesQuery = useQuery<string[]>({
    queryKey: runId ? runKeys.sectionNodeIds(runId) : ['runs', 'sectionNodeIds', 'none'],
    queryFn: () => Promise.resolve(EMPTY_SECTION_IDS),
    enabled: false,
    initialData: EMPTY_SECTION_IDS,
    staleTime: Infinity,
  });

  useEffect(() => {
    if (!runId) return;
    // Only skips a run whose terminal status is *already cached*: a run id whose detail has never been
    // fetched still opens a subscription, which `done` (or the caller's next run id) closes. Harmless,
    // and not worth the extra fetch it would take to avoid.
    const cachedRun = queryClient.getQueryData<Run>(runKeys.detail(runId));
    if (cachedRun && TERMINAL_STATUSES.has(cachedRun.status)) return;
    return acquire(runId, queryClient, projectId);
  }, [runId, projectId, queryClient]);

  const events = eventsQuery.data ?? EMPTY_EVENTS;

  return {
    events,
    sectionNodeIds: new Set(sectionNodesQuery.data ?? EMPTY_SECTION_IDS),
  };
}
