import { keepPreviousData, queryOptions, useMutation, useQueryClient } from '@tanstack/react-query';

import { apiBaseUrl, apiClient, unwrap } from '@/api/client';
import type { SourceFigure, SourceFigureUpdate } from '@/api/types';

import { projectKeys } from './keys';

/** The API's maximum page size. */
export const FIGURES_PAGE = 200;

export const figures = {
  /** Every figure of a source, set-aside ones included, in reading order. */
  ofSource: (projectId: string, sourceId: string) =>
    queryOptions({
      queryKey: projectKeys.sourceFigures(projectId, sourceId),
      queryFn: () =>
        unwrap(
          apiClient.GET('/api/v1/projects/{project_id}/sources/{source_id}/figures', {
            params: { path: { project_id: projectId, source_id: sourceId } },
          }),
        ),
    }),

  /** One page of the project's kept figures, optionally only those matching `q` (every word). */
  search: (projectId: string, params: { q?: string; limit?: number; offset?: number } = {}) =>
    queryOptions({
      queryKey: [...projectKeys.figures(projectId), 'search', params],
      queryFn: () =>
        unwrap(
          apiClient.GET('/api/v1/projects/{project_id}/figures', {
            params: { path: { project_id: projectId }, query: params },
          }),
        ),
      placeholderData: keepPreviousData,
    }),
};

/** The figure's picture: `thumb` is a JPEG at most 320 px on its long edge. */
export function figureImageUrl(projectId: string, key: string, size: 'thumb' | 'full'): string {
  return `${apiBaseUrl}/api/v1/projects/${encodeURIComponent(projectId)}/figures/${encodeURIComponent(key)}/image?size=${size}`;
}

/**
 * Sets a figure's caption and/or whether it is set aside. On success the figure is replaced in its
 * source's list at once; the project's kept figures and the source list (its `figuresCount`) are
 * refetched.
 */
export function useUpdateFigureMutation(projectId: string, sourceId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ figureId, body }: { figureId: string; body: SourceFigureUpdate }) =>
      unwrap(
        apiClient.PATCH('/api/v1/projects/{project_id}/sources/{source_id}/figures/{figure_id}', {
          params: { path: { project_id: projectId, source_id: sourceId, figure_id: figureId } },
          body,
        }),
      ),
    onSuccess: (figure, { body }) => {
      queryClient.setQueryData<SourceFigure[]>(
        projectKeys.sourceFigures(projectId, sourceId),
        (current) => current?.map((item) => (item.id === figure.id ? figure : item)),
      );
      void queryClient.invalidateQueries({
        queryKey: [...projectKeys.figures(projectId), 'search'],
      });
      if (body.excluded != null) {
        void queryClient.invalidateQueries({ queryKey: projectKeys.sources(projectId) });
      }
    },
  });
}
