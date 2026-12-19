import { useQuery } from '@tanstack/react-query';
import { useCallback, useEffect, useMemo } from 'react';
import { toast } from 'sonner';

import { ApiError, apiClient, unwrap } from '@/api/client';
import { auth } from '@/api/queries/auth';
import type { OutlineDraftNode, RunStatus } from '@/api/types';
import { handleLlmKeyRequired } from '@/features/account/lib/llm-key-error';
import { keyDraft } from '@/features/outline/draft';
import { settledProposal, useOutlineDraftStore } from '@/stores/outline-draft-store';

const POLL_MS = 1500;
const ACTIVE: readonly RunStatus[] = ['queued', 'running'];

function problemText(error: unknown, fallback: string): string {
  const problem = error instanceof ApiError ? error.problem : undefined;
  return problem?.detail ?? problem?.title ?? fallback;
}

function cancelRun(runId: string): void {
  void unwrap(
    apiClient.POST('/api/v1/runs/{run_id}/cancel', { params: { path: { run_id: runId } } }),
  ).catch(() => undefined); // already finished: nothing to stop
}

/** Stop following (and stop) the running proposal, keeping the draft's text. */
export function abandonProposal(projectId: string): void {
  const store = useOutlineDraftStore.getState();
  const proposal = store.drafts[projectId]?.proposal;
  if (proposal && ACTIVE.includes(proposal.status)) cancelRun(proposal.runId);
  if (proposal) store.patch(projectId, { proposal: null, pending: false });
}

/** Stop the project's running proposal (if any) and throw the draft away. */
export function discardDraft(projectId: string): void {
  abandonProposal(projectId);
  useOutlineDraftStore.getState().reset(projectId);
}

/**
 * One read of the proposal: its draft, diffed against the outline as it is now, with the version
 * to apply it against. `force` reads a finished proposal again (Apply found the outline changed).
 */
export async function readProposal(projectId: string, { force = false } = {}): Promise<void> {
  const store = useOutlineDraftStore.getState();
  const draft = store.drafts[projectId];
  const proposal = draft?.proposal;
  if (!proposal || (!force && !ACTIVE.includes(proposal.status))) return;
  const ticket = draft.ticket;
  try {
    let etag: string | null = null;
    const body = await unwrap(
      apiClient
        .GET('/api/v1/projects/{project_id}/outline/proposals/{run_id}', {
          params: { path: { project_id: projectId, run_id: proposal.runId } },
        })
        .then((result) => {
          etag = result.response.headers.get('ETag');
          return result;
        }),
    );
    const now = useOutlineDraftStore.getState().drafts[projectId];
    if (now?.ticket !== ticket || now.proposal?.runId !== proposal.runId) return;
    const done = !ACTIVE.includes(body.status);
    if (body.status === 'cancelled' && body.nodes.length === 0) {
      store.patch(projectId, { proposal: null, pending: false, rows: null });
      return;
    }
    store.patch(projectId, {
      rows: body.nodes.length > 0 ? keyDraft(body.nodes) : now.rows,
      etag,
      proposal: { runId: proposal.runId, status: body.status },
      pending: !done,
      error: body.status === 'failed' ? (body.error ?? 'The proposal failed') : null,
    });
  } catch (error) {
    const now = useOutlineDraftStore.getState().drafts[projectId];
    if (now?.ticket === ticket) {
      store.patch(projectId, { error: problemText(error, 'Could not read the proposal') });
    }
  }
}

/**
 * Outline proposals (issue #185): Propose starts a `plan` run - the whole outline, building on what
 * the composer holds, or one node's sections - and its draft is read every 1.5 s while it runs, so
 * chapters appear first and fill in with sections as the engine plans them; it is then reviewed
 * and applied like an import. `usePollProposal` is mounted once per studio (the outline pane).
 */
export function useOutlineProposal(projectId: string) {
  const start = useCallback(
    async ({ nodeId, hint }: { nodeId?: string; hint?: string } = {}) => {
      const store = useOutlineDraftStore.getState();
      abandonProposal(projectId);
      const ticket = (store.drafts[projectId]?.ticket ?? 0) + 1;
      store.patch(projectId, {
        ticket,
        pending: true,
        error: null,
        ...(nodeId ? {} : { open: true }),
      });
      try {
        const run = await unwrap(
          apiClient.POST('/api/v1/projects/{project_id}/outline/proposals', {
            params: { path: { project_id: projectId } },
            body: { ...(nodeId ? { nodeId } : {}), ...(hint?.trim() ? { hint: hint.trim() } : {}) },
          }),
        );
        if (useOutlineDraftStore.getState().drafts[projectId]?.ticket !== ticket) {
          cancelRun(run.id); // the author moved on (typed, discarded, started another)
          return;
        }
        store.patch(projectId, {
          proposal: { runId: run.id, status: run.status },
          rows: null,
          input: null,
          choices: {},
        });
      } catch (error) {
        if (useOutlineDraftStore.getState().drafts[projectId]?.ticket !== ticket) return;
        store.patch(projectId, { pending: false });
        if (!handleLlmKeyRequired(error)) {
          toast.error(problemText(error, 'Could not start the proposal'));
        }
      }
    },
    [projectId],
  );

  const stop = useCallback(() => {
    const proposal = useOutlineDraftStore.getState().drafts[projectId]?.proposal;
    if (proposal) cancelRun(proposal.runId);
  }, [projectId]);

  return useMemo(() => ({ start, stop }), [start, stop]);
}

/** Whether a proposal says anything the outline does not: a node to add, remove, rename or move. */
function proposesChanges(nodes: readonly OutlineDraftNode[]): boolean {
  return nodes.some(
    (node) =>
      node.state !== 'matched' ||
      Boolean(node.renamedFrom) ||
      Boolean(node.moved) ||
      proposesChanges(node.children ?? []),
  );
}

/**
 * After a reload (or in a new tab) the user's latest proposal of the project comes back from the
 * server: a running one is followed again, a finished (or stopped, with something planned) one is
 * shown for review unless this browser already applied, discarded or replaced it, or the outline
 * already says what it proposes. A colleague's proposal is theirs to review (and to stop).
 */
export async function restoreProposal(projectId: string, userId: string): Promise<void> {
  if (useOutlineDraftStore.getState().drafts[projectId]) return;
  let latest: { id: string; status: RunStatus; startedById?: string | null } | undefined;
  try {
    const page = await unwrap(
      apiClient.GET('/api/v1/projects/{project_id}/runs', {
        params: { path: { project_id: projectId }, query: { kind: ['plan'], limit: 1 } },
      }),
    );
    latest = page.items[0];
  } catch {
    return; // nothing to restore is the safe answer
  }
  const store = useOutlineDraftStore.getState();
  if (
    !latest ||
    latest.startedById !== userId ||
    store.drafts[projectId] ||
    settledProposal(projectId) === latest.id
  ) {
    return;
  }
  if (ACTIVE.includes(latest.status)) {
    store.patch(projectId, {
      open: true,
      pending: true,
      proposal: { runId: latest.id, status: latest.status },
    });
    return;
  }
  if (latest.status !== 'succeeded' && latest.status !== 'cancelled') return;
  try {
    let etag: string | null = null;
    const body = await unwrap(
      apiClient
        .GET('/api/v1/projects/{project_id}/outline/proposals/{run_id}', {
          params: { path: { project_id: projectId, run_id: latest.id } },
        })
        .then((result) => {
          etag = result.response.headers.get('ETag');
          return result;
        }),
    );
    if (useOutlineDraftStore.getState().drafts[projectId] || !proposesChanges(body.nodes)) return;
    store.patch(projectId, {
      open: true,
      rows: keyDraft(body.nodes),
      etag,
      proposal: { runId: latest.id, status: body.status },
    });
  } catch {
    // The proposal is gone or unreadable: start from an empty draft.
  }
}

/**
 * Reads the running proposal's draft until it finishes, one read at a time; on mount it first
 * restores the project's latest proposal (`restoreProposal`).
 */
export function usePollProposal(projectId: string): void {
  const proposal = useOutlineDraftStore((state) => state.drafts[projectId]?.proposal ?? null);
  const runId = proposal?.runId ?? null;
  const active = proposal ? ACTIVE.includes(proposal.status) : false;
  const userId = useQuery(auth.me()).data?.id ?? null;

  useEffect(() => {
    if (userId) void restoreProposal(projectId, userId);
  }, [projectId, userId]);

  useEffect(() => {
    if (!runId || !active) return;
    let stopped = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    async function loop() {
      await readProposal(projectId);
      if (!stopped) timer = setTimeout(() => void loop(), POLL_MS);
    }
    void loop();
    return () => {
      stopped = true;
      clearTimeout(timer);
    };
  }, [projectId, runId, active]);
}
