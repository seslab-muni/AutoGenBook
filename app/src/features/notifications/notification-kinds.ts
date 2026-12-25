import {
  CircleCheck,
  CircleX,
  MessageSquare,
  Reply,
  Sparkles,
  UserCheck,
  UserMinus,
  UserPlus,
  UserRoundCog,
  UserRoundPlus,
  type LucideIcon,
} from 'lucide-react';

import type { Notification, NotificationKind } from '@/api/types';

/** Each kind's icon and the name a screen reader and the icon's tooltip give it. */
export const NOTIFICATION_KINDS: Record<
  NotificationKind,
  { icon: LucideIcon; label: string; className?: string }
> = {
  run_succeeded: { icon: CircleCheck, label: 'Run finished', className: 'text-success-text' },
  run_failed: { icon: CircleX, label: 'Run failed', className: 'text-destructive' },
  member_added: { icon: UserPlus, label: 'Added to the project' },
  role_changed: { icon: UserRoundCog, label: 'Role changed' },
  member_removed: { icon: UserMinus, label: 'Removed from the project' },
  comment_reply: { icon: Reply, label: 'Reply' },
  section_comment: { icon: MessageSquare, label: 'Comment' },
  suggestion_pending: { icon: Sparkles, label: 'Suggestion waiting' },
  invite_accepted: { icon: UserCheck, label: 'Invite accepted' },
  access_request: { icon: UserRoundPlus, label: 'Access request' },
};

/** "Notifications" or "Notifications, 3 unread": the bell's accessible name. */
export function notificationsLabel(unread: number): string {
  return unread > 0 ? `Notifications, ${unread} unread` : 'Notifications';
}

type Target =
  | { to: '/accounts' }
  | { to: '/p/$projectId'; params: { projectId: string }; search: { node?: string } }
  | { to: '/p/$projectId/runs/$runId'; params: { projectId: string; runId: string } };

/** Where a line leads; none for a project one is no longer in. */
export function notificationTarget(item: Notification): Target | null {
  if (item.kind === 'access_request') return { to: '/accounts' };
  const projectId = item.projectId;
  if (!projectId) return null;
  if ((item.kind === 'run_succeeded' || item.kind === 'run_failed') && item.runId) {
    return { to: '/p/$projectId/runs/$runId', params: { projectId, runId: item.runId } };
  }
  return {
    to: '/p/$projectId',
    params: { projectId },
    search: item.nodeId ? { node: item.nodeId } : {},
  };
}
