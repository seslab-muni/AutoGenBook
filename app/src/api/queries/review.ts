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
};
