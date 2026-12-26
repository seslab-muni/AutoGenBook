import { useCallback, useRef } from 'react';
import { queryOptions, useMutation, useQueryClient } from '@tanstack/react-query';

import { apiClient, unwrap } from '@/api/client';
import type { BibliographyLookup, Page, Source, SourceCreate, SourceUpdate } from '@/api/types';

import { projectKeys } from './keys';

/** Multi-file uploads in `SourcesDialog` fire one `useAddSourceMutation` success per file within
 * the same second; invalidating on every single one caused a refetch burst that tripped nginx's
 * request-rate limit (issue #106). Debouncing collapses a whole upload batch into one refetch. */
const INVALIDATE_DEBOUNCE_MS = 500;

/** How often the open Sources table refetches its list while an upload-time job (a record lookup,
 * ...) is queued or running on any of its sources. */
export const SOURCE_JOBS_POLL_MS = 2_000;
/** The longest wait between two refetches: the wait grows with how long the jobs have not moved. */
export const SOURCE_JOBS_POLL_MAX_MS = 30_000;
/** Polling stops when no active job has changed (status or `updatedAt`) for this long: a job stuck
 * in the queue is not worth a request every 30 s; the next refetch for any other reason (a
 * mutation, window focus) starts it again. */
export const SOURCE_JOBS_STALL_MS = 5 * 60_000;

/** The active jobs' ids, states and last updates: changes whenever any of them moves on. */
export function activeJobsSignature(page: Page<Source> | undefined): string {
  return (page?.items ?? [])
    .flatMap((source) => source.jobs)
    .filter((job) => job.status === 'queued' || job.status === 'running')
    .map((job) => `${job.id}:${job.status}:${job.updatedAt}`)
    .sort()
    .join('|');
}

/**
 * The `refetchInterval` for the one view that watches a source list's jobs (the Sources table):
 * every `SOURCE_JOBS_POLL_MS` while a job moves, backing off towards `SOURCE_JOBS_POLL_MAX_MS` the
 * longer none does, and stopping after `SOURCE_JOBS_STALL_MS` without a change. It is not part of
 * `sources.list`, so the list's other readers (the editor, the outline's scope picker) never poll.
 * Each page of the list (`queryHash`) backs off on its own jobs.
 */
export function useSourceJobsPolling(): (query: {
  queryHash: string;
  state: { data: Page<Source> | undefined };
}) => number | false {
  const seen = useRef(new Map<string, { signature: string; since: number }>());
  return useCallback((query) => {
    const signature = activeJobsSignature(query.state.data);
    const now = Date.now();
    let last = seen.current.get(query.queryHash);
    if (last?.signature !== signature) {
      last = { signature, since: now };
      seen.current.set(query.queryHash, last);
    }
    if (!signature) return false;
    const stalled = now - last.since;
    if (stalled >= SOURCE_JOBS_STALL_MS) return false;
    return Math.min(SOURCE_JOBS_POLL_MAX_MS, Math.max(SOURCE_JOBS_POLL_MS, stalled / 2));
  }, []);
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
        // Issue #375: a file attached to a "no file yet" entry takes it off that list.
        void queryClient.invalidateQueries({ queryKey: projectKeys.library(projectId) });
        // `exact`: the detail's own `sourcesCount`, not every query nested under it.
        void queryClient.invalidateQueries({
          queryKey: projectKeys.detail(projectId),
          exact: true,
        });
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
      void queryClient.invalidateQueries({ queryKey: projectKeys.figures(projectId) });
      void queryClient.invalidateQueries({ queryKey: projectKeys.citations(projectId) });
      void queryClient.invalidateQueries({ queryKey: projectKeys.detail(projectId), exact: true });
    },
  });
}

function sourcePath(projectId: string, sourceId: string) {
  return { params: { path: { project_id: projectId, source_id: sourceId } } };
}

/** Stores a source's updated copy and refetches the list (its row and the rail's counts) and the
 * citations rendered from its record. */
function useSourceChanged(projectId: string) {
  const queryClient = useQueryClient();
  return (source: Source) => {
    queryClient.setQueryData(projectKeys.source(projectId, source.id), source);
    void queryClient.invalidateQueries({ queryKey: projectKeys.sources(projectId) });
    void queryClient.invalidateQueries({ queryKey: projectKeys.citations(projectId) });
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
