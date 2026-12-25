import { http, HttpResponse } from 'msw';

import type { Notification } from '@/api/types';

import { db } from './db';
import { problemResponse } from './problem';

/** Issue #383, as the API answers: the mock user's stored notifications (`db.notifications`,
 * newest first), and for administrators one unread line per new access request. */
function visible(): Notification[] {
  const requests: Notification[] = db.isAdmin
    ? db.accessRequests
        .filter((r) => r.status === 'new')
        .map((r) => ({
          id: r.id,
          kind: 'access_request',
          createdAt: r.createdAt,
          read: false,
          actorName: r.displayName,
          count: 1,
        }))
    : [];
  return [...db.notifications, ...requests].sort((a, b) => b.createdAt.localeCompare(a.createdAt));
}

export const notificationHandlers = [
  http.get('*/api/v1/notifications/unread', () => {
    const items = visible().filter((n) => !n.read);
    return HttpResponse.json({
      unread: items.length,
      accessRequests: items.filter((n) => n.kind === 'access_request').length,
    });
  }),
  http.get('*/api/v1/notifications', ({ request }) => {
    const url = new URL(request.url);
    const limit = Number(url.searchParams.get('limit') ?? 50);
    const offset = Number(url.searchParams.get('offset') ?? 0);
    const items = visible();
    return HttpResponse.json({
      items: items.slice(offset, offset + limit),
      total: items.length,
      limit,
      offset,
      unread: items.filter((n) => !n.read).length,
    });
  }),
  http.post('*/api/v1/notifications/read', () => {
    let changed = 0;
    db.notifications = db.notifications.map((n) => {
      if (n.read) return n;
      changed += 1;
      return { ...n, read: true };
    });
    return HttpResponse.json({ changed });
  }),
  http.patch('*/api/v1/notifications/:notificationId', async ({ params, request }) => {
    const { read } = (await request.json()) as { read: boolean };
    const index = db.notifications.findIndex((n) => n.id === params.notificationId);
    if (index < 0) {
      return problemResponse(
        404,
        'Not Found',
        new URL(request.url).pathname,
        'notification does not exist',
        'notification_not_found',
      );
    }
    const updated = { ...db.notifications[index]!, read };
    db.notifications[index] = updated;
    return HttpResponse.json(updated);
  }),
];
