import { queryOptions } from '@tanstack/react-query';

import { apiClient, unwrap } from '@/api/client';

import { projectKeys } from './keys';

/** How the text came to be (issue #384): the book's record and statement, and one section's. */
export const provenance = {
  book: (projectId: string) =>
    queryOptions({
      queryKey: projectKeys.provenance(projectId),
      queryFn: () =>
        unwrap(
          apiClient.GET('/api/v1/projects/{project_id}/provenance', {
            params: { path: { project_id: projectId } },
          }),
        ),
      staleTime: 0,
    }),
  section: (projectId: string, nodeId: string) =>
    queryOptions({
      queryKey: [...projectKeys.provenance(projectId), 'section', nodeId] as const,
      queryFn: async () =>
        (await unwrap(
          apiClient.GET('/api/v1/projects/{project_id}/outline/{node_id}/provenance', {
            params: { path: { project_id: projectId, node_id: nodeId } },
          }),
        )) ?? null,
      staleTime: 0,
    }),
};
