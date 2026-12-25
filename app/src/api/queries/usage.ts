import { queryOptions } from '@tanstack/react-query';

import { apiClient, unwrap } from '@/api/client';

/** Whose usage: one's own, a project's (its owner), everyone's (administrators). */
export type UsageScope =
  { kind: 'mine' } | { kind: 'project'; projectId: string } | { kind: 'all' };

/**
 * What runs and copilot requests consumed (issue #364) since `since` (an ISO time; `undefined` for
 * all time): `GET /usage`, `GET /projects/{id}/usage` or `GET /admin/usage`.
 */
export const usage = {
  report: (scope: UsageScope, since: string | undefined) =>
    queryOptions({
      queryKey: [
        'usage',
        scope.kind,
        scope.kind === 'project' ? scope.projectId : '',
        since ?? 'all',
      ] as const,
      queryFn: () => {
        const query = since ? { since } : {};
        if (scope.kind === 'project') {
          return unwrap(
            apiClient.GET('/api/v1/projects/{project_id}/usage', {
              params: { path: { project_id: scope.projectId }, query },
            }),
          );
        }
        return scope.kind === 'all'
          ? unwrap(apiClient.GET('/api/v1/admin/usage', { params: { query } }))
          : unwrap(apiClient.GET('/api/v1/usage', { params: { query } }));
      },
    }),
};
