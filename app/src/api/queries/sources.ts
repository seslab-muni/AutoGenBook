import { useRef } from 'react';
import { queryOptions, useMutation, useQueryClient } from '@tanstack/react-query';

import { apiClient, unwrap } from '@/api/client';
import type { BibliographyLookup, Page, Source, SourceCreate, SourceUpdate } from '@/api/types';

import { projectKeys } from './keys';

/** Multi-file uploads in `SourcesDialog` fire one `useAddSourceMutation` success per file within
 * the same second; invalidating on every single one caused a refetch burst that tripped nginx's
 * request-rate limit (issue #106). Debouncing collapses a whole upload batch into one refetch. */
const INVALIDATE_DEBOUNCE_MS = 500;

/** How often the source list refetches while an upload-time job (a record lookup, ...) is queued
 * or running on any of its sources; it stops once none is. */
export const SOURCE_JOBS_POLL_MS = 2_000;

function anyActiveJob(page: Page<Source> | undefined): boolean {
  return (
    page?.items.some((source) =>
      source.jobs.some((job) => job.status === 'queued' || job.status === 'running'),
    ) ?? false
  );
}

export const sources = {
  list: (projectId: string, params: { limit?: number; offset?: number } = {}) =>
    queryOptions({
      queryKey: [...projectKeys.sources(projectId), params],
      queryFn: () =>
        unwrap(
          apiClient.GET('/api/v1/projects/{project_id}/sources', {
            params: { path: { project_id: projectId }, query: params },
          }),
        ),
      refetchInterval: (query) => (anyActiveJob(query.state.data) ? SOURCE_JOBS_POLL_MS : false),
    }),

  detail: (projectId: string, sourceId: string) =>
    queryOptions({
      queryKey: projectKeys.source(projectId, sourceId),
      queryFn: () =>
        unwrap(
          apiClient.GET('/api/v1/projects/{project_id}/sources/{source_id}', {
            params: { path: { project_id: projectId, source_id: sourceId } },
          }),
        ),
    }),
};

/** On success: invalidates `projectKeys.sources(projectId)` and `projectKeys.detail(projectId)`
 * (its embedded `sourcesCount`), debounced so a batch of near-simultaneous successes (a multi-file
 * upload) collapses into one refetch instead of one per file (issue #106). */
export function useAddSourceMutation(projectId: string) {
  const queryClient = useQueryClient();
  const invalidateTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  return useMutation({
    mutationFn: (body: SourceCreate) =>
      unwrap(
        apiClient.POST('/api/v1/projects/{project_id}/sources', {
          params: { path: { project_id: projectId } },
          body,
        }),
      ),
    onSuccess: () => {
      if (invalidateTimer.current) clearTimeout(invalidateTimer.current);
      invalidateTimer.current = setTimeout(() => {
        void queryClient.invalidateQueries({ queryKey: projectKeys.sources(projectId) });
        void queryClient.invalidateQueries({ queryKey: projectKeys.detail(projectId) });
      }, INVALIDATE_DEBOUNCE_MS);
    },
  });
}

/** On success: updates the source's own cache entry and invalidates the project's source list. */
export function useUpdateSourceMutation(projectId: string, sourceId: string) {
  const onChanged = useSourceChanged(projectId);
  return useMutation({
    mutationFn: (body: SourceUpdate) =>
      unwrap(
        apiClient.PATCH('/api/v1/projects/{project_id}/sources/{source_id}', {
          ...sourcePath(projectId, sourceId),
          body,
        }),
      ),
    onSuccess: onChanged,
  });
}

/** On success: invalidates `projectKeys.sources(projectId)`, `projectKeys.outline(projectId)` and
 * `projectKeys.detail(projectId)` — detaching a source prunes it from every node's `sourceIds`
 * server-side, and a node left empty falls back to `inherit` (issue #138). The detail
 * invalidation already cascades to the outline; it's listed explicitly so that dependency
 * survives a query-key reshuffle. */
export function useRemoveSourceMutation(projectId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (sourceId: string) =>
      unwrap(
        apiClient.DELETE('/api/v1/projects/{project_id}/sources/{source_id}', {
          params: { path: { project_id: projectId, source_id: sourceId } },
        }),
      ),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: projectKeys.sources(projectId) });
      void queryClient.invalidateQueries({ queryKey: projectKeys.outline(projectId) });
      void queryClient.invalidateQueries({ queryKey: projectKeys.detail(projectId) });
    },
  });
}

function sourcePath(projectId: string, sourceId: string) {
  return { params: { path: { project_id: projectId, source_id: sourceId } } };
}

/** Stores a source's updated copy and refetches the list (its row and the rail's counts). */
function useSourceChanged(projectId: string) {
  const queryClient = useQueryClient();
  return (source: Source) => {
    queryClient.setQueryData(projectKeys.source(projectId, source.id), source);
    void queryClient.invalidateQueries({ queryKey: projectKeys.sources(projectId) });
  };
}

/** Accepts a `suggested` record as it is (`bibStatus` becomes `manual`). `bibResolvedAt` is the
 * suggestion's as the user saw it: the API answers 409 (`bib_changed`) when a lookup has replaced
 * it since, which the caller shows inline; the list is refetched so the new suggestion shows. */
export function useConfirmSourceRecordMutation(projectId: string, sourceId: string) {
  const queryClient = useQueryClient();
  const onChanged = useSourceChanged(projectId);
  return useMutation({
    mutationFn: (bibResolvedAt: string) =>
      unwrap(
        apiClient.POST('/api/v1/projects/{project_id}/sources/{source_id}/bibliography/confirm', {
          ...sourcePath(projectId, sourceId),
          body: { bibResolvedAt },
        }),
      ),
    onSuccess: onChanged,
    onError: () => {
      void queryClient.invalidateQueries({ queryKey: projectKeys.sources(projectId) });
    },
    meta: { handlesErrors: true },
  });
}

/** A record for one DOI, ISBN, arXiv id or BibTeX entry; nothing is stored. Its errors (422 bad
 * identifier, 404 unknown, 429 too many lookups, 503 lookups off) are shown inline by the caller. */
export function useLookupSourceRecordMutation(projectId: string, sourceId: string) {
  return useMutation({
    mutationFn: (body: BibliographyLookup) =>
      unwrap(
        apiClient.POST('/api/v1/projects/{project_id}/sources/{source_id}/bibliography/lookup', {
          ...sourcePath(projectId, sourceId),
          body,
        }),
      ),
    meta: { handlesErrors: true },
  });
}

/** Queues the record lookup again; the list then polls until it finishes. */
export function useResolveSourceRecordMutation(projectId: string, sourceId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: () =>
      unwrap(
        apiClient.POST('/api/v1/projects/{project_id}/sources/{source_id}/jobs', {
          ...sourcePath(projectId, sourceId),
          body: { kind: 'bibliography' },
        }),
      ),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: projectKeys.sources(projectId) });
    },
  });
}
