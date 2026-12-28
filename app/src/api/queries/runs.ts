import { queryOptions, useMutation, useQueryClient } from '@tanstack/react-query';

import { apiClient, unwrap } from '@/api/client';
import type {
  ArtifactKind,
  CitationCheckRequest,
  ExportRequest,
  Run,
  RunOptionsIn,
  RunStatus,
} from '@/api/types';

import { projectKeys, runKeys } from './keys';

export const runs = {
  list: (
    projectId: string,
    params: { limit?: number; offset?: number; status?: RunStatus[] } = {},
  ) =>
    queryOptions({
      queryKey: [...projectKeys.runs(projectId), params],
      queryFn: () =>
        unwrap(
          apiClient.GET('/api/v1/projects/{project_id}/runs', {
            params: { path: { project_id: projectId }, query: params },
          }),
        ),
    }),

  detail: (runId: string) =>
    queryOptions({
      queryKey: runKeys.detail(runId),
      queryFn: () =>
        unwrap(apiClient.GET('/api/v1/runs/{run_id}', { params: { path: { run_id: runId } } })),
    }),

  events: (runId: string, params: { afterSeq?: number; limit?: number } = {}) =>
    queryOptions({
      queryKey: [...runKeys.events(runId), params],
      queryFn: () =>
        unwrap(
          apiClient.GET('/api/v1/runs/{run_id}/events', {
            params: { path: { run_id: runId }, query: params },
          }),
        ),
    }),

  artifacts: (
    runId: string,
    params: { kind?: ArtifactKind; limit?: number; offset?: number } = {},
  ) =>
    queryOptions({
      queryKey: [...runKeys.artifacts(runId), params],
      queryFn: () =>
        unwrap(
          apiClient.GET('/api/v1/runs/{run_id}/artifacts', {
            params: { path: { run_id: runId }, query: params },
          }),
        ),
    }),

  /**
   * `GET /runs/{id}/artifacts/summary`'s `countsByKind` (issue #129 review, fix 6) — every
   * `ArtifactKind` this run has at least one artifact for, with its total count. Backs the run
   * detail route's "N of M sections generated" counter (`countsByKind.section`) and lets
   * `ArtifactsList`'s per-kind fetches size themselves correctly instead of a single flat
   * `limit: 200` page, where `section_reviews/*` (alphabetically before `sections/*`) could
   * crowd `sections/*.md` off the page on a big enough book.
   */
  artifactsSummary: (runId: string) =>
    queryOptions({
      queryKey: runKeys.artifactsSummary(runId),
      queryFn: () =>
        unwrap(
          apiClient.GET('/api/v1/runs/{run_id}/artifacts/summary', {
            params: { path: { run_id: runId } },
          }),
        ),
    }),
};

/** On success: invalidates the project's run list and detail (its `lastRunId`/`resumable` change once a run starts). */
export function useCreateRunMutation(projectId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    // Its callers show every refusal themselves (a key refusal with the way to the account settings).
    meta: { handlesErrors: true },
    mutationFn: (body: RunOptionsIn) =>
      unwrap(
        apiClient.POST('/api/v1/projects/{project_id}/runs', {
          params: { path: { project_id: projectId } },
          body,
        }),
      ),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: projectKeys.runs(projectId) });
      void queryClient.invalidateQueries({ queryKey: projectKeys.outline(projectId) });
      void queryClient.invalidateQueries({ queryKey: projectKeys.detail(projectId), exact: true });
      // The hub's cards show each project's last run from the list (issue #327).
      void queryClient.invalidateQueries({ queryKey: projectKeys.lists() });
    },
  });
}

/**
 * Optimistically sets the run's cached `status` to `cancelled` (issue #21's `ConfirmDialog`
 * flow reads this back immediately rather than waiting on the response); rolls back on error
 * (e.g. a 409 because the run had already reached a terminal state). On success: syncs the
 * cache with the server's copy and invalidates the project's run list so `useProjectRuns`
 * (which derives the active run from that list) stops treating this run as active right away,
 * rather than waiting for its next poll.
 */
export function useCancelRunMutation() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (runId: string) =>
      unwrap(
        apiClient.POST('/api/v1/runs/{run_id}/cancel', { params: { path: { run_id: runId } } }),
      ),
    onMutate: async (runId) => {
      await queryClient.cancelQueries({ queryKey: runKeys.detail(runId) });
      const previous = queryClient.getQueryData<Run>(runKeys.detail(runId));
      if (previous) {
        queryClient.setQueryData<Run>(runKeys.detail(runId), { ...previous, status: 'cancelled' });
      }
      return { previous };
    },
    onError: (_error, runId, context) => {
      if (context?.previous) queryClient.setQueryData(runKeys.detail(runId), context.previous);
    },
    onSuccess: (run) => {
      queryClient.setQueryData(runKeys.detail(run.id), run);
      void queryClient.invalidateQueries({ queryKey: projectKeys.runs(run.projectId) });
      void queryClient.invalidateQueries({ queryKey: projectKeys.lists() });
    },
  });
}

/** On success: invalidates the base run's artifact list and its project's run list (the new export run appears there). */
export function useExportRunMutation(runId: string, projectId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    // Its callers show every refusal themselves (a key refusal with the way to the account settings).
    meta: { handlesErrors: true },
    mutationFn: (body: ExportRequest) =>
      unwrap(
        apiClient.POST('/api/v1/runs/{run_id}/exports', {
          params: { path: { run_id: runId } },
          body,
        }),
      ),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: runKeys.artifacts(runId) });
      void queryClient.invalidateQueries({ queryKey: projectKeys.runs(projectId) });
      void queryClient.invalidateQueries({ queryKey: projectKeys.lists() });
    },
  });
}

/**
 * Resumes a failed/cancelled full run from its existing work dir (issue #124): `POST
 * /runs/{id}/retry` creates a new `full` run sharing the old one's work directory. On success,
 * seeds the new run's detail cache directly (the caller navigates straight there) and
 * invalidates the project's run list and detail so `useProjectRuns`'s poll picks up the new
 * active run right away, the same as `useCreateRunMutation`.
 */
export function useRetryRunMutation(projectId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    // Its callers show every refusal themselves (a key refusal with the way to the account settings).
    meta: { handlesErrors: true },
    mutationFn: (runId: string) =>
      unwrap(
        apiClient.POST('/api/v1/runs/{run_id}/retry', { params: { path: { run_id: runId } } }),
      ),
    onSuccess: (newRun) => {
      queryClient.setQueryData(runKeys.detail(newRun.id), newRun);
      void queryClient.invalidateQueries({ queryKey: projectKeys.runs(projectId) });
      void queryClient.invalidateQueries({ queryKey: projectKeys.outline(projectId) });
      void queryClient.invalidateQueries({ queryKey: projectKeys.detail(projectId), exact: true });
      void queryClient.invalidateQueries({ queryKey: projectKeys.lists() });
    },
  });
}

/**
 * Issue #386: checks the citations of a section, of every section under a chapter, or (`nodeId`
 * null) of the whole book as they now stand - a `citation_check` run on the starter's key. On
 * success: the project's run list (the run shows there and in the section's header).
 */
export function useCitationCheckMutation(projectId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    // Its callers show every refusal themselves (a key refusal with the way to the account settings).
    meta: { handlesErrors: true },
    mutationFn: (body: CitationCheckRequest) =>
      unwrap(
        apiClient.POST('/api/v1/projects/{project_id}/citation-checks', {
          params: { path: { project_id: projectId } },
          body,
        }),
      ),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: projectKeys.runs(projectId) });
    },
  });
}
