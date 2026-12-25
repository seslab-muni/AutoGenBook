import { queryOptions, useMutation, useQueryClient } from '@tanstack/react-query';

import { apiClient, unwrap } from '@/api/client';
import type { LibraryDecision } from '@/api/types';

import { projectKeys } from './keys';

/** An export as read from the person's disk. */
export interface LibraryFile {
  fileName: string;
  text: string;
}

/** Imported references no source is yet: `GET /projects/{id}/library` (issue #375). */
export const library = {
  entries: (projectId: string) =>
    queryOptions({
      queryKey: projectKeys.library(projectId),
      queryFn: () =>
        unwrap(
          apiClient.GET('/api/v1/projects/{project_id}/library', {
            params: { path: { project_id: projectId } },
          }),
        ),
    }),
};

export function usePreviewLibraryMutation(projectId: string) {
  return useMutation({
    meta: { handlesErrors: true },
    mutationFn: (file: LibraryFile) =>
      unwrap(
        apiClient.POST('/api/v1/projects/{project_id}/library/preview', {
          params: { path: { project_id: projectId } },
          body: file,
        }),
      ),
  });
}

export function useImportLibraryMutation(projectId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    meta: { handlesErrors: true },
    mutationFn: ({ file, decisions }: { file: LibraryFile; decisions: LibraryDecision[] }) =>
      unwrap(
        apiClient.POST('/api/v1/projects/{project_id}/library/import', {
          params: { path: { project_id: projectId } },
          body: { ...file, decisions },
        }),
      ),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: projectKeys.sources(projectId) });
      void queryClient.invalidateQueries({ queryKey: projectKeys.library(projectId) });
      void queryClient.invalidateQueries({ queryKey: projectKeys.citations(projectId) });
    },
  });
}

export function useRemoveLibraryEntryMutation(projectId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (entryId: string) =>
      unwrap(
        apiClient.DELETE('/api/v1/projects/{project_id}/library/{entry_id}', {
          params: { path: { project_id: projectId, entry_id: entryId } },
        }),
      ),
    onSettled: () =>
      void queryClient.invalidateQueries({ queryKey: projectKeys.library(projectId) }),
  });
}
