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

/** Stop the project's running proposal (if any) and throw the draft away. */
export function discardDraft(projectId: string): void {
  const store = useOutlineDraftStore.getState();
  const proposal = store.drafts[projectId]?.proposal;
  if (proposal && ACTIVE.includes(proposal.status)) {
    void apiClient.POST('/api/v1/runs/{run_id}/cancel', {
      params: { path: { run_id: proposal.runId } },
    });
  }
  store.reset(projectId);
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
        if (useOutlineDraftStore.getState().drafts[projectId]?.ticket !== ticket) return;
        store.patch(projectId, {
          proposal: { runId: run.id, status: run.status },
          rows: null,
          input: null,
          choices: {},
        });
      } catch (error) {
        store.patch(projectId, { pending: false });
        if (!handleLlmKeyRequired(error))
          toast.error(problemText(error, 'Could not start the proposal'));
      }
    },
    [projectId],
  );

  const stop = useCallback(() => {
    const proposal = useOutlineDraftStore.getState().drafts[projectId]?.proposal;
    if (!proposal) return;
    void apiClient.POST('/api/v1/runs/{run_id}/cancel', {
      params: { path: { run_id: proposal.runId } },
    });
  }, [projectId]);

  return useMemo(() => ({ start, stop }), [start, stop]);
}

/** Reads the running proposal's draft until it finishes. */
export function usePollProposal(projectId: string): void {
  const proposal = useOutlineDraftStore((state) => state.drafts[projectId]?.proposal ?? null);
  const runId = proposal?.runId ?? null;
  const active = proposal ? ACTIVE.includes(proposal.status) : false;

  useEffect(() => {
    if (!runId || !active) return;
    let stopped = false;
    async function poll() {
      const store = useOutlineDraftStore.getState();
      const ticket = store.drafts[projectId]?.ticket;
      try {
        let etag: string | null = null;
        const body = await unwrap(
          apiClient
            .GET('/api/v1/projects/{project_id}/outline/proposals/{run_id}', {
              params: { path: { project_id: projectId, run_id: runId as string } },
            })
            .then((result) => {
              etag = result.response.headers.get('ETag');
              return result;
            }),
        );
        const now = useOutlineDraftStore.getState().drafts[projectId];
        if (stopped || now?.ticket !== ticket || now?.proposal?.runId !== runId) return;
        const done = !ACTIVE.includes(body.status);
        store.patch(projectId, {
          rows: body.nodes.length > 0 ? keyDraft(body.nodes) : now.rows,
          etag,
          proposal: { runId: runId as string, status: body.status },
          pending: !done,
          error: body.status === 'failed' ? (body.error ?? 'The proposal failed') : null,
        });
        if (body.status === 'cancelled' && body.nodes.length === 0) store.reset(projectId);
      } catch (error) {
        if (!stopped)
          store.patch(projectId, {
            pending: false,
            error: problemText(error, 'Could not read the proposal'),
          });
      }
    }
    void poll();
    const timer = setInterval(() => void poll(), POLL_MS);
    return () => {
      stopped = true;
      clearInterval(timer);
    };
  }, [projectId, runId, active]);
}
