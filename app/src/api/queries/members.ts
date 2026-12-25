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

/** Removes another member (the owner). Leaving is `useLeaveProjectMutation`. */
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

/** Hands the project over. The answer is the new member list, cached at once, so the dialog never
 * shows the former owner's controls on their own row while the project's `can` is re-read. */
export function useTransferProjectMutation(projectId: string) {
  const queryClient = useQueryClient();
  const refresh = useRefresh(projectId);
  return useMutation({
    mutationFn: (userId: string) =>
      unwrap(
        apiClient.POST('/api/v1/projects/{project_id}/owner', {
          params: { path: { project_id: projectId } },
          body: { userId },
        }),
      ),
    onSuccess: (list) => {
      queryClient.setQueryData(projectKeys.members(projectId), list);
      refresh(true);
    },
  });
}

/**
 * Leaves the project (`DELETE .../members/{own id}`). The caller goes somewhere else first
 * (`onLeft`); only then is the project dropped from the cache and the lists re-read, so nothing
 * still on screen asks for a project that now answers 404.
 */
export function useLeaveProjectMutation(projectId: string, onLeft: () => Promise<unknown> | void) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (ownId: string) =>
      unwrap(
        apiClient.DELETE('/api/v1/projects/{project_id}/members/{user_id}', {
          params: { path: { project_id: projectId, user_id: ownId } },
        }),
      ),
    onSuccess: async () => {
      await onLeft();
      queryClient.removeQueries({ queryKey: projectKeys.detail(projectId) });
      void queryClient.invalidateQueries({ queryKey: projectKeys.lists() });
    },
  });
}

/** The project's pending invite links (issue #348): `GET /projects/{id}/invites` (owner). */
export const invites = {
  list: (projectId: string) =>
    queryOptions({
      queryKey: projectKeys.invites(projectId),
      queryFn: () =>
        unwrap(
          apiClient.GET('/api/v1/projects/{project_id}/invites', {
            params: { path: { project_id: projectId } },
          }),
        ),
    }),
};

export function useCreateInviteMutation(projectId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    meta: { handlesErrors: true },
    mutationFn: (body: MemberCreate) =>
      unwrap(
        apiClient.POST('/api/v1/projects/{project_id}/invites', {
          params: { path: { project_id: projectId } },
          body,
        }),
      ),
    onSuccess: () =>
      void queryClient.invalidateQueries({ queryKey: projectKeys.invites(projectId) }),
  });
}

export function useRevokeInviteMutation(projectId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    meta: { handlesErrors: true },
    mutationFn: (inviteId: string) =>
      unwrap(
        apiClient.DELETE('/api/v1/projects/{project_id}/invites/{invite_id}', {
          params: { path: { project_id: projectId, invite_id: inviteId } },
        }),
      ),
    onSuccess: () =>
      void queryClient.invalidateQueries({ queryKey: projectKeys.invites(projectId) }),
  });
}
