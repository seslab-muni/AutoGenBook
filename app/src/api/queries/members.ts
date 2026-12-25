import { queryOptions, useMutation, useQueryClient } from '@tanstack/react-query';

import { apiClient, unwrap } from '@/api/client';
import type { MemberCreate, MemberRole } from '@/api/types';

import { projectKeys } from './keys';

/** Who is in a project and in what role (issue #341): `GET /projects/{id}/members`. */
export const members = {
  list: (projectId: string) =>
    queryOptions({
      queryKey: projectKeys.members(projectId),
      queryFn: () =>
        unwrap(
          apiClient.GET('/api/v1/projects/{project_id}/members', {
            params: { path: { project_id: projectId } },
          }),
        ),
    }),
};

/** After any change the member list is read again; a transfer also changes the project's owner
 * and the caller's own `myRole`/`can`, so the project and the lists follow. */
function useRefresh(projectId: string) {
  const queryClient = useQueryClient();
  return (everything = false) => {
    void queryClient.invalidateQueries({ queryKey: projectKeys.members(projectId) });
    if (everything) {
      void queryClient.invalidateQueries({ queryKey: projectKeys.detail(projectId), exact: true });
      void queryClient.invalidateQueries({ queryKey: projectKeys.lists() });
    }
  };
}

export function useAddMemberMutation(projectId: string) {
  const refresh = useRefresh(projectId);
  return useMutation({
    mutationFn: (body: MemberCreate) =>
      unwrap(
        apiClient.POST('/api/v1/projects/{project_id}/members', {
          params: { path: { project_id: projectId } },
          body,
        }),
      ),
    onSuccess: () => refresh(),
  });
}

export function useUpdateMemberMutation(projectId: string) {
  const refresh = useRefresh(projectId);
  return useMutation({
    mutationFn: ({ userId, role }: { userId: string; role: MemberRole }) =>
      unwrap(
        apiClient.PATCH('/api/v1/projects/{project_id}/members/{user_id}', {
          params: { path: { project_id: projectId, user_id: userId } },
          body: { role },
        }),
      ),
    onSuccess: () => refresh(),
  });
}

/** Removes a member, or - with one's own id - leaves the project. */
export function useRemoveMemberMutation(projectId: string) {
  const refresh = useRefresh(projectId);
  return useMutation({
    mutationFn: (userId: string) =>
      unwrap(
        apiClient.DELETE('/api/v1/projects/{project_id}/members/{user_id}', {
          params: { path: { project_id: projectId, user_id: userId } },
        }),
      ),
    onSuccess: () => refresh(true),
  });
}

export function useTransferProjectMutation(projectId: string) {
  const refresh = useRefresh(projectId);
  return useMutation({
    mutationFn: (userId: string) =>
      unwrap(
        apiClient.POST('/api/v1/projects/{project_id}/owner', {
          params: { path: { project_id: projectId } },
          body: { userId },
        }),
      ),
    onSuccess: () => refresh(true),
  });
}
