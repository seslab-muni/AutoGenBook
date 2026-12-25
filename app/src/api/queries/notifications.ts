import { queryOptions, useMutation, useQueryClient } from '@tanstack/react-query';

import { apiClient, unwrap } from '@/api/client';
import type { NotificationList } from '@/api/types';

import { notificationKeys } from './keys';

/** How often the header asks for the unread count (issue #383). Paused while the tab is hidden
 * (TanStack Query's default) and refreshed when it comes back. */
export const NOTIFICATIONS_POLL_MS = 60_000;

const LIST_LIMIT = 50;

/** The signed-in person's notifications (`GET /notifications`, `GET /notifications/unread`). */
export const notifications = {
  unread: () =>
    queryOptions({
      queryKey: notificationKeys.unread(),
      queryFn: () => unwrap(apiClient.GET('/api/v1/notifications/unread')),
      refetchInterval: NOTIFICATIONS_POLL_MS,
      refetchOnWindowFocus: true,
    }),
  list: () =>
    queryOptions({
      queryKey: notificationKeys.list(),
      queryFn: () =>
        unwrap(
          apiClient.GET('/api/v1/notifications', { params: { query: { limit: LIST_LIMIT } } }),
        ),
      staleTime: 0,
    }),
};

function useRefreshNotifications() {
  const queryClient = useQueryClient();
  return () => void queryClient.invalidateQueries({ queryKey: notificationKeys.all });
}

/** Mark one read or unread: the list changes at once, the count follows from the server. */
export function useMarkNotificationMutation() {
  const queryClient = useQueryClient();
  const refresh = useRefreshNotifications();
  return useMutation({
    mutationFn: ({ id, read }: { id: string; read: boolean }) =>
      unwrap(
        apiClient.PATCH('/api/v1/notifications/{notification_id}', {
          params: { path: { notification_id: id } },
          body: { read },
        }),
      ),
    onMutate: ({ id, read }) => {
      queryClient.setQueryData<NotificationList>(notificationKeys.list(), (page) =>
        page
          ? {
              ...page,
              items: page.items.map((item) => (item.id === id ? { ...item, read } : item)),
            }
          : page,
      );
    },
    onSettled: refresh,
  });
}

export function useMarkAllNotificationsReadMutation() {
  const refresh = useRefreshNotifications();
  return useMutation({
    mutationFn: () => unwrap(apiClient.POST('/api/v1/notifications/read')),
    onSuccess: refresh,
  });
}
