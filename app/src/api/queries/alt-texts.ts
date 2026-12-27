import { queryOptions, useMutation, useQueryClient } from '@tanstack/react-query';

import { apiClient, unwrap } from '@/api/client';
import type { AltTextRunRequest, AltTextUpdate, PlacedFigure, PlacedFigures } from '@/api/types';

import { projectKeys } from './keys';

/**
 * Issue #459. Under the outline's key: the placed figures follow the text (a placement edited away
 * leaves the list), and a run that ends refreshes the outline and, with it, the drafts it wrote.
 */
export const altTextKeys = {
  placed: (projectId: string) => [...projectKeys.outline(projectId), 'figures-placed'] as const,
};

export const altTexts = {
  placed: (projectId: string) =>
    queryOptions({
      queryKey: altTextKeys.placed(projectId),
      queryFn: () =>
        unwrap(
          apiClient.GET('/api/v1/projects/{project_id}/figures/placed', {
            params: { path: { project_id: projectId } },
          }),
        ),
    }),
};

/** A person's word on a figure's text alternative: confirm, correct, write or clear it. */
export function useSaveAltTextMutation(projectId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    // The dialog shows its own failures beside the figure.
    meta: { handlesErrors: true },
    mutationFn: ({ figureKey, body }: { figureKey: string; body: AltTextUpdate }) =>
      unwrap(
        apiClient.PUT('/api/v1/projects/{project_id}/figures/{figure_key}/alt', {
          params: { path: { project_id: projectId, figure_key: figureKey } },
          body,
        }),
      ),
    onSuccess: async (saved: PlacedFigure) => {
      // A list fetch that started before this write must not land after it with the older text.
      await queryClient.cancelQueries({ queryKey: altTextKeys.placed(projectId) });
      queryClient.setQueryData<PlacedFigures>(altTextKeys.placed(projectId), (current) => {
        if (current === undefined) return current;
        const items = current.items.map((f) => (f.key === saved.key ? saved : f));
        return {
          items,
          unconfirmed: items.filter((f) => !f.isTable && f.altState !== 'confirmed').length,
        };
      });
      // The fetch cancelled above may have carried a run's new drafts: fetch the list again.
      void queryClient.invalidateQueries({ queryKey: altTextKeys.placed(projectId) });
      void queryClient.invalidateQueries({ queryKey: projectKeys.figures(projectId) });
      void queryClient.invalidateQueries({ queryKey: projectKeys.provenance(projectId) });
    },
  });
}

/** Draft text alternatives (of these figures, or of every unconfirmed one): an `alt_text` run. */
export function useDraftAltTextsMutation(projectId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    meta: { handlesErrors: true },
    mutationFn: (body: AltTextRunRequest) =>
      unwrap(
        apiClient.POST('/api/v1/projects/{project_id}/alt-text-runs', {
          params: { path: { project_id: projectId } },
          body,
        }),
      ),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: projectKeys.runs(projectId) });
    },
  });
}
