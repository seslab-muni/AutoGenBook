import { queryOptions } from '@tanstack/react-query';

import { apiClient, unwrap } from '@/api/client';

import { projectKeys } from './keys';

/** The book-wide review overview (issue #310): each section's first open issue, issues by type. */
export const review = {
  overview: (projectId: string) =>
    queryOptions({
      queryKey: projectKeys.review(projectId),
      queryFn: () =>
        unwrap(
          apiClient.GET('/api/v1/projects/{project_id}/review', {
            params: { path: { project_id: projectId } },
          }),
        ),
    }),
  rounds: (projectId: string, nodeId: string) =>
    queryOptions({
      queryKey: projectKeys.reviewRounds(projectId, nodeId),
      queryFn: async () =>
        (
          await unwrap(
            apiClient.GET('/api/v1/projects/{project_id}/outline/{node_id}/review-rounds', {
              params: { path: { project_id: projectId, node_id: nodeId } },
            }),
          )
        ).rounds,
    }),
};
