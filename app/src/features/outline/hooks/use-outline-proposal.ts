import { useCallback, useEffect, useMemo } from 'react';
import { toast } from 'sonner';

import { ApiError, apiClient, unwrap } from '@/api/client';
import type { RunStatus } from '@/api/types';
import { handleLlmKeyRequired } from '@/features/account/lib/llm-key-error';
import { keyDraft } from '@/features/outline/draft';
import { useOutlineDraftStore } from '@/stores/outline-draft-store';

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

/** Whether the project's draft follows a proposal that is still being made. */
export function proposalActive(projectId: string): boolean {
  const proposal = useOutlineDraftStore.getState().drafts[projectId]?.proposal;
  return proposal !== null && proposal !== undefined && ACTIVE.includes(proposal.status);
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

/** Reads the running proposal's draft until it finishes, one read at a time. */
export function usePollProposal(projectId: string): void {
  const proposal = useOutlineDraftStore((state) => state.drafts[projectId]?.proposal ?? null);
  const runId = proposal?.runId ?? null;
  const active = proposal ? ACTIVE.includes(proposal.status) : false;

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
