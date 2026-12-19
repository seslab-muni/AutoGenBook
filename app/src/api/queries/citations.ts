import { queryOptions } from '@tanstack/react-query';

import { apiClient, unwrap } from '@/api/client';

import { projectKeys, systemKeys } from './keys';

export const citations = {
  /** The CSL styles the engine ships (`GET /citation-styles`); they change only with a deploy. */
  styles: () =>
    queryOptions({
      queryKey: [...systemKeys.all, 'citation-styles'],
      queryFn: () => unwrap(apiClient.GET('/api/v1/citation-styles')),
      staleTime: Infinity,
    }),

  /**
   * The project's citation clusters and bibliography rendered in `style` (`null`: the project's
   * own). Under the project's detail key, so invalidating the project refetches it; the API's
   * `ETag` makes an unchanged refetch a `304` the browser answers from its cache. The previous
   * style's rendering stays on screen while another one loads.
   */
  preview: (projectId: string, style: string | null) =>
    queryOptions({
      queryKey: [...projectKeys.detail(projectId), 'citations', style],
      queryFn: () =>
        unwrap(
          apiClient.GET('/api/v1/projects/{project_id}/citations', {
            params: { path: { project_id: projectId }, query: style ? { style } : {} },
          }),
        ),
      placeholderData: (previous, previousQuery) =>
        previousQuery?.queryKey[2] === projectId ? previous : undefined,
    }),
};
