import { queryOptions, useMutation, useQueryClient } from '@tanstack/react-query';

import { apiClient, unwrap } from '@/api/client';
import type { ChapterDigest, ChapterDigestUpdate, DigestRunRequest } from '@/api/types';

import { projectKeys } from './keys';

/**
 * Issue #449. Under the outline's key: a run that ends refreshes the outline and, with it, the
 * digests it drafted (`use-run-stream`).
 */
export const digestKeys = {
  all: (projectId: string) => [...projectKeys.outline(projectId), 'digests'] as const,
  list: (projectId: string) => [...digestKeys.all(projectId), 'list'] as const,
  versions: (projectId: string, nodeId: string) =>
    [...digestKeys.all(projectId), 'versions', nodeId] as const,
  glossary: (projectId: string) => [...digestKeys.all(projectId), 'glossary'] as const,
};

export const digests = {
  list: (projectId: string) =>
    queryOptions({
      queryKey: digestKeys.list(projectId),
      queryFn: async () =>
        (
          await unwrap(
            apiClient.GET('/api/v1/projects/{project_id}/digests', {
              params: { path: { project_id: projectId } },
            }),
          )
        ).items,
    }),
  versions: (projectId: string, nodeId: string) =>
    queryOptions({
      queryKey: digestKeys.versions(projectId, nodeId),
      queryFn: async () =>
        (
          await unwrap(
            apiClient.GET('/api/v1/projects/{project_id}/digests/{node_id}/versions', {
              params: { path: { project_id: projectId, node_id: nodeId } },
            }),
          )
        ).items,
      staleTime: 0,
    }),
  glossary: (projectId: string) =>
    queryOptions({
      queryKey: digestKeys.glossary(projectId),
      queryFn: () =>
        unwrap(
          apiClient.GET('/api/v1/projects/{project_id}/glossary', {
            params: { path: { project_id: projectId } },
          }),
        ),
    }),
};

function useDigestWrite(projectId: string) {
  const queryClient = useQueryClient();
  return async (saved: ChapterDigest) => {
    // A list fetch that started before this write must not land after it with the older text.
    await queryClient.cancelQueries({ queryKey: digestKeys.list(projectId) });
    queryClient.setQueryData<ChapterDigest[]>(digestKeys.list(projectId), (current) =>
      current === undefined
        ? current
        : current.some((d) => d.nodeId === saved.nodeId)
          ? current.map((d) => (d.nodeId === saved.nodeId ? saved : d))
          : [...current, saved],
    );
    void queryClient.invalidateQueries({ queryKey: digestKeys.glossary(projectId) });
    void queryClient.invalidateQueries({ queryKey: digestKeys.versions(projectId, saved.nodeId) });
    void queryClient.invalidateQueries({ queryKey: projectKeys.provenance(projectId) });
  };
}

/** A person's summary and key terms of a chapter. */
export function useSaveDigestMutation(projectId: string, nodeId: string) {
  const written = useDigestWrite(projectId);
  return useMutation({
    // The callers show their own failures (the save state, a conflict, a refused run).
    meta: { handlesErrors: true },
    mutationFn: (body: ChapterDigestUpdate) =>
      unwrap(
        apiClient.PUT('/api/v1/projects/{project_id}/digests/{node_id}', {
          params: { path: { project_id: projectId, node_id: nodeId } },
          body,
        }),
      ),
    onSuccess: written,
  });
}

/** An earlier text of the digest, made its text again. */
export function useRestoreDigestMutation(projectId: string, nodeId: string) {
  const written = useDigestWrite(projectId);
  return useMutation({
    // The callers show their own failures (the save state, a conflict, a refused run).
    meta: { handlesErrors: true },
    mutationFn: ({
      versionId,
      expectedContentHash,
    }: {
      versionId: string;
      expectedContentHash: string;
    }) =>
      unwrap(
        apiClient.POST(
          '/api/v1/projects/{project_id}/digests/{node_id}/versions/{version_id}/restore',
          {
            params: { path: { project_id: projectId, node_id: nodeId, version_id: versionId } },
            body: { expectedContentHash },
          },
        ),
      ),
    onSuccess: written,
  });
}

/** Draft a chapter's digest (or every chapter's) from the text as it stands: a `digest` run. */
export function useDraftDigestsMutation(projectId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    // The callers show their own failures (the save state, a conflict, a refused run).
    meta: { handlesErrors: true },
    mutationFn: (body: DigestRunRequest) =>
      unwrap(
        apiClient.POST('/api/v1/projects/{project_id}/digest-runs', {
          params: { path: { project_id: projectId } },
          body,
        }),
      ),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: projectKeys.runs(projectId) });
    },
  });
}
