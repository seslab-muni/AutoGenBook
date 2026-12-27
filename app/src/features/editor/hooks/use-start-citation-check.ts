import { useCallback } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { toast } from 'sonner';

import { ApiError } from '@/api/client';
import { handleLlmKeyRequired } from '@/features/account/lib/llm-key-error';
import { useCitationCheckMutation } from '@/api/queries/runs';
import { problemMessage } from '@/features/editor/margin/errors';
import { trackRun } from '@/features/runs/hooks/use-run-stream';

/** Why a citation check was refused, by the API's problem `code`. */
const REFUSALS: Record<string, string> = {
  check_active: 'A citation check is already running.',
  outline_changed: 'The outline changed since the last run. Start a full run first.',
  nothing_to_check: 'There is no text to check here.',
};

function refusal(error: unknown): string {
  const code = error instanceof ApiError ? error.problem?.['code'] : undefined;
  return (typeof code === 'string' && REFUSALS[code]) || problemMessage(error);
}

/**
 * Issue #386 (A4): starts the citation check of a section, a chapter or (`null`) the whole book - the
 * check a run ends with, on the text as it now stands, on the key of whoever asks - and follows it,
 * so its chips and review cards refresh when it ends.
 */
export function useStartCitationCheck(projectId: string): {
  start: (nodeId: string | null) => void;
  /** A request is on its way: another click would only be refused. */
  pending: boolean;
} {
  const queryClient = useQueryClient();
  const start = useCitationCheckMutation(projectId);
  const run = useCallback(
    (nodeId: string | null) => {
      if (start.isPending) return;
      start.mutate(
        { nodeId },
        {
          onSuccess: (run) => {
            trackRun(run.id, queryClient, projectId);
          },
          onError: (error) => {
            if (!handleLlmKeyRequired(error)) toast.error(refusal(error));
          },
        },
      );
    },
    [start, queryClient, projectId],
  );
  return { start: run, pending: start.isPending };
}
