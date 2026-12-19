import { useCallback, useEffect, useRef } from 'react';

import { ApiError, apiClient, unwrap } from '@/api/client';
import { uploadFile } from '@/api/upload';
import { keyDraft } from '@/features/outline/draft';
import { useOutlineDraftStore } from '@/stores/outline-draft-store';

const PARSE_DEBOUNCE_MS = 350;

function problemText(error: unknown, fallback: string): string {
  const problem = error instanceof ApiError ? error.problem : undefined;
  return problem?.detail ?? problem?.title ?? fallback;
}

/**
 * Turns the composer's input into a draft (issue #185): typed or pasted text is parsed as it
 * changes (debounced), a dropped file is uploaded and parsed - always by the engine, through
 * `POST .../outline/parse`, which also diffs it against the current outline. Only the answer to the
 * latest input is kept.
 */
export function useOutlineImport(projectId: string) {
  const patch = useOutlineDraftStore((state) => state.patch);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const latest = useRef(0);

  useEffect(
    () => () => {
      if (timer.current) clearTimeout(timer.current);
    },
    [],
  );

  const parse = useCallback(
    async (body: { text: string } | { fileId: string }) => {
      const ticket = ++latest.current;
      patch(projectId, { pending: true, error: null });
      try {
        let etag: string | null = null;
        const draft = await unwrap(
          apiClient
            .POST('/api/v1/projects/{project_id}/outline/parse', {
              params: { path: { project_id: projectId } },
              body,
            })
            .then((result) => {
              etag = result.response.headers.get('ETag');
              return result;
            }),
        );
        if (ticket !== latest.current) return;
        patch(projectId, {
          rows: draft.nodes.length > 0 ? keyDraft(draft.nodes) : null,
          warnings: draft.warnings,
          etag,
          choices: {},
          pending: false,
        });
      } catch (error) {
        if (ticket !== latest.current) return;
        patch(projectId, {
          pending: false,
          error: problemText(error, 'Could not read the outline'),
        });
      }
    },
    [patch, projectId],
  );

  const setText = useCallback(
    (text: string) => {
      patch(projectId, { text });
      if (timer.current) clearTimeout(timer.current);
      if (!text.trim()) {
        latest.current += 1;
        patch(projectId, { rows: null, warnings: [], error: null, pending: false });
        return;
      }
      timer.current = setTimeout(() => void parse({ text }), PARSE_DEBOUNCE_MS);
    },
    [patch, parse, projectId],
  );

  const importFile = useCallback(
    async (file: File) => {
      const ticket = ++latest.current;
      patch(projectId, { pending: true, error: null });
      try {
        const uploaded = await uploadFile(file);
        if (ticket !== latest.current) return;
        await parse({ fileId: uploaded.id });
      } catch (error) {
        if (ticket !== latest.current) return;
        patch(projectId, {
          pending: false,
          error: problemText(error, 'Could not upload the file'),
        });
      }
    },
    [patch, parse, projectId],
  );

  /** Parse the current text again (after Apply was refused because the outline changed). */
  const refresh = useCallback(() => {
    const text = useOutlineDraftStore.getState().drafts[projectId]?.text ?? '';
    if (text.trim()) void parse({ text });
  }, [parse, projectId]);

  return { setText, importFile, refresh };
}
