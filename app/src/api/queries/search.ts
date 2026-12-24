import { queryOptions } from '@tanstack/react-query';

import { apiClient, unwrap } from '@/api/client';

import { projectKeys } from './keys';

/** Passages the server finds per query (one embedding request each). */
export const SEARCH_LIMIT = 20;

export const search = {
  /**
   * `POST /projects/{id}/search` (issue #292): passages of the book found by their words and by
   * meaning. A query that changes cancels the request in flight (TanStack hands it the signal);
   * answers stay fresh for a minute, so walking back to an earlier query asks nothing.
   */
  book: (projectId: string, query: string) =>
    queryOptions({
      queryKey: [...projectKeys.search(projectId), query],
      queryFn: ({ signal }) =>
        unwrap(
          apiClient.POST('/api/v1/projects/{project_id}/search', {
            params: { path: { project_id: projectId } },
            body: { query, limit: SEARCH_LIMIT },
            signal,
          }),
        ),
      staleTime: 60_000,
      retry: false,
    }),
};
