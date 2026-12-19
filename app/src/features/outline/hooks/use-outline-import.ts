import { useCallback, useEffect, useRef } from 'react';

import { ApiError, apiClient, unwrap } from '@/api/client';
import { uploadFile } from '@/api/upload';
import { keyDraft } from '@/features/outline/draft';
import { abandonProposal, readProposal } from '@/features/outline/hooks/use-outline-proposal';
import { useOutlineDraftStore } from '@/stores/outline-draft-store';

const PARSE_DEBOUNCE_MS = 350;

function problemText(error: unknown, fallback: string): string {
  const problem = error instanceof ApiError ? error.problem : undefined;
  return problem?.detail ?? problem?.title ?? fallback;
}

type ParseInput = { text: string } | { fileId: string };

/** A new input (or a reset) makes every earlier parse stale; returns the new ticket. */
function nextTicket(projectId: string): number {
  const store = useOutlineDraftStore.getState();
  const ticket = (store.drafts[projectId]?.ticket ?? 0) + 1;
  store.patch(projectId, { ticket, pending: true, error: null });
  return ticket;
}

function isCurrent(projectId: string, ticket: number): boolean {
  return useOutlineDraftStore.getState().drafts[projectId]?.ticket === ticket;
}

async function parse(projectId: string, input: ParseInput, ticket: number): Promise<void> {
  const { patch } = useOutlineDraftStore.getState();
  try {
    let etag: string | null = null;
    const draft = await unwrap(
      apiClient
        .POST('/api/v1/projects/{project_id}/outline/parse', {
          params: { path: { project_id: projectId } },
          body: input,
        })
        .then((result) => {
          etag = result.response.headers.get('ETag');
          return result;
        }),
    );
    if (!isCurrent(projectId, ticket)) return;
    patch(projectId, {
      rows: draft.nodes.length > 0 ? keyDraft(draft.nodes) : null,
      warnings: draft.warnings,
      etag,
      input,
      choices: {},
      pending: false,
    });
  } catch (error) {
    if (!isCurrent(projectId, ticket)) return;
    patch(projectId, { pending: false, error: problemText(error, 'Could not read the outline') });
  }
}

/** Diff the draft again (Apply found that the outline changed since): parse its input again, or
 * read its proposal again. */
export function reparseDraft(projectId: string): void {
  const draft = useOutlineDraftStore.getState().drafts[projectId];
  if (draft?.input) void parse(projectId, draft.input, nextTicket(projectId));
  else if (draft?.proposal) void readProposal(projectId, { force: true });
}

/**
 * Turns the composer's input into a draft (issue #185): typed or pasted text is parsed as it
 * changes (debounced), an imported file is uploaded and parsed - always by the engine, through
 * `POST .../outline/parse`, which also diffs it against the current outline. Every input and every
 * reset takes a new ticket in the store and only the answer to the current ticket is kept; while an
 * input waits for its answer the draft is pending (Apply is off).
 */
export function useOutlineImport(projectId: string) {
  const patch = useOutlineDraftStore((state) => state.patch);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(
    () => () => {
      if (timer.current) clearTimeout(timer.current);
    },
    [],
  );

  const setText = useCallback(
    (text: string) => {
      patch(projectId, { text });
      // Typing takes the draft back from a proposal still being made.
      if (useOutlineDraftStore.getState().drafts[projectId]?.proposal) abandonProposal(projectId);
      if (timer.current) clearTimeout(timer.current);
      const ticket = nextTicket(projectId);
      if (!text.trim()) {
        patch(projectId, { rows: null, warnings: [], input: null, pending: false });
        return;
      }
      timer.current = setTimeout(() => void parse(projectId, { text }, ticket), PARSE_DEBOUNCE_MS);
    },
    [patch, projectId],
  );

  const importFile = useCallback(
    async (file: File) => {
      if (timer.current) clearTimeout(timer.current);
      const ticket = nextTicket(projectId);
      try {
        const uploaded = await uploadFile(file);
        if (!isCurrent(projectId, ticket)) return;
        await parse(projectId, { fileId: uploaded.id }, ticket);
      } catch (error) {
        if (!isCurrent(projectId, ticket)) return;
        patch(projectId, {
          pending: false,
          error: problemText(error, 'Could not upload the file'),
        });
      }
    },
    [patch, projectId],
  );

  return { setText, importFile };
}
