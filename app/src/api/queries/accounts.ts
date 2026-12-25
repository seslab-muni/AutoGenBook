import { queryOptions, useMutation, useQueryClient } from '@tanstack/react-query';

import { apiClient, unwrap } from '@/api/client';
import { forgetAccountState } from '@/auth/forget-account';
import { appUrl } from '@/lib/app-path';

import { accountKeys, authKeys, notificationKeys } from './keys';

/** The link the app shows once, for whoever hands it over: the token rides in the fragment, so
 * it never reaches a server log or a `Referer` (issue #348). */
export function joinUrl(token: string): string {
  return `${appUrl('/join')}#${token}`;
}

/** Every account, for administrators (`GET /admin/users`). */
export const accounts = {
  list: () =>
    queryOptions({
      queryKey: accountKeys.list(),
      queryFn: () => unwrap(apiClient.GET('/api/v1/admin/users')),
    }),
};

/** Requests for an account from the public page (`GET /admin/access-requests`, issue #355). */
export const accessRequests = {
  list: () =>
    queryOptions({
      queryKey: accountKeys.accessRequests(),
      queryFn: () => unwrap(apiClient.GET('/api/v1/admin/access-requests')),
    }),
};

/** Approve (the account and its password link), dismiss or delete a request. */
export function useApproveAccessRequestMutation() {
  const refresh = useRefreshAccounts();
  return useMutation({
    meta: { handlesErrors: true },
    mutationFn: (requestId: string) =>
      unwrap(
        apiClient.POST('/api/v1/admin/access-requests/{request_id}/approve', {
          params: { path: { request_id: requestId } },
        }),
      ),
    onSuccess: refresh,
  });
}

export function useDismissAccessRequestMutation() {
  const refresh = useRefreshAccounts();
  return useMutation({
    meta: { handlesErrors: true },
    mutationFn: (requestId: string) =>
      unwrap(
        apiClient.POST('/api/v1/admin/access-requests/{request_id}/dismiss', {
          params: { path: { request_id: requestId } },
        }),
      ),
    onSuccess: refresh,
  });
}

export function useDeleteAccessRequestMutation() {
  const refresh = useRefreshAccounts();
  return useMutation({
    meta: { handlesErrors: true },
    mutationFn: (requestId: string) =>
      unwrap(
        apiClient.DELETE('/api/v1/admin/access-requests/{request_id}', {
          params: { path: { request_id: requestId } },
        }),
      ),
    onSuccess: refresh,
  });
}

/** Delete every new and/or dismissed request (approved ones stay). */
export function useDeleteAccessRequestsMutation() {
  const refresh = useRefreshAccounts();
  return useMutation({
    meta: { handlesErrors: true },
    mutationFn: (status: ('new' | 'dismissed')[]) =>
      unwrap(apiClient.DELETE('/api/v1/admin/access-requests', { params: { query: { status } } })),
    onSuccess: refresh,
  });
}

function useRefreshAccounts() {
  const queryClient = useQueryClient();
  return () => {
    void queryClient.invalidateQueries({ queryKey: accountKeys.all });
    // A decided access request leaves the bell's count and list too (issue #383).
    void queryClient.invalidateQueries({ queryKey: notificationKeys.all });
  };
}

export function useCreateAccountMutation() {
  const refresh = useRefreshAccounts();
  return useMutation({
    // Every caller says the refusal itself (inline or its own toast).
    meta: { handlesErrors: true },
    mutationFn: (body: { email: string; displayName: string }) =>
      unwrap(apiClient.POST('/api/v1/admin/users', { body })),
    onSuccess: refresh,
  });
}

export function useSetAccountActiveMutation() {
  const refresh = useRefreshAccounts();
  return useMutation({
    // Every caller says the refusal itself (inline or its own toast).
    meta: { handlesErrors: true },
    mutationFn: ({ userId, isActive }: { userId: string; isActive: boolean }) =>
      unwrap(
        apiClient.PATCH('/api/v1/admin/users/{user_id}', {
          params: { path: { user_id: userId } },
          body: { isActive },
        }),
      ),
    onSuccess: refresh,
  });
}

export function usePasswordLinkMutation() {
  return useMutation({
    // Every caller says the refusal itself (inline or its own toast).
    meta: { handlesErrors: true },
    mutationFn: (userId: string) =>
      unwrap(
        apiClient.POST('/api/v1/admin/users/{user_id}/password-link', {
          params: { path: { user_id: userId } },
        }),
      ),
  });
}

/** What a one-time link is for (`POST /join/lookup`; the token never goes in a URL). */
export function useJoinLookupMutation() {
  return useMutation({
    // Every caller says the refusal itself (inline or its own toast).
    meta: { handlesErrors: true },
    mutationFn: (token: string) =>
      unwrap(apiClient.POST('/api/v1/join/lookup', { body: { token } })),
  });
}

/** Uses a link and signs in: as with a sign-in, nothing another account left in the cache
 * survives it. */
export function useJoinMutation() {
  const queryClient = useQueryClient();
  return useMutation({
    // Every caller says the refusal itself (inline or its own toast).
    meta: { handlesErrors: true },
    mutationFn: (body: { token: string; password?: string; displayName?: string }) =>
      unwrap(apiClient.POST('/api/v1/join', { body })),
    onSuccess: (joined) => {
      forgetAccountState(queryClient);
      queryClient.setQueryData(authKeys.me(), joined.user);
    },
  });
}
