import { useCallback } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { toast } from 'sonner';

import { ApiError } from '@/api/client';
import { handleLlmKeyRequired } from '@/features/account/lib/llm-key-error';
import { useDraftDigestsMutation } from '@/api/queries/digests';
import { problemMessage } from '@/features/editor/margin/errors';
import { trackRun } from '@/features/runs/hooks/use-run-stream';

/** Why a digest run was refused, by the API's problem `code`. */
const REFUSALS: Record<string, string> = {
  check_active: 'A citation check or a summary is already running.',
  outline_changed: 'The outline changed since the last run. Start a full run first.',
  nothing_to_summarise: 'There is no text to summarise here.',
  digests_off: 'Chapter summaries are switched off in the project settings.',
};

function refusal(error: unknown): string {
  const code = error instanceof ApiError ? error.problem?.['code'] : undefined;
  return (typeof code === 'string' && REFUSALS[code]) || problemMessage(error);
}

/**
 * Issue #449: drafts a chapter's summary and key terms (or, `null`, every chapter's) from the text as
 * it now stands - a run on the key of whoever asks - and follows it, so the digest refreshes when
 * it ends.
 */
export function useDraftDigests(projectId: string): {
  start: (nodeId: string | null) => void;
  pending: boolean;
} {
  const queryClient = useQueryClient();
  const draft = useDraftDigestsMutation(projectId);
  const start = useCallback(
    (nodeId: string | null) => {
      if (draft.isPending) return;
      draft.mutate(
        { nodeId },
        {
          onSuccess: (run) => trackRun(run.id, queryClient, projectId),
          onError: (error) => {
            if (!handleLlmKeyRequired(error)) toast.error(refusal(error));
          },
        },
      );
    },
    [draft, queryClient, projectId],
  );
  return { start, pending: draft.isPending };
}
