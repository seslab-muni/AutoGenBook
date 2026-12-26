import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { useNavigate } from '@tanstack/react-router';
import { Bell, CheckCheck } from 'lucide-react';

import {
  notifications,
  useMarkAllNotificationsReadMutation,
  useMarkNotificationMutation,
} from '@/api/queries/notifications';
import type { Notification, RunKind } from '@/api/types';
import { CountDot } from '@/components/count-dot';
import { Button } from '@/components/ui/button';
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover';
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip';
import { useNow } from '@/features/editor/lib/use-now';
import { ROLE_ICONS } from '@/features/projects/access';
import { formatRelativeTime, RUN_KIND_LABELS } from '@/features/runs/lib/run-format';
import { cn } from '@/lib/utils';

import { NOTIFICATION_KINDS, notificationsLabel, notificationTarget } from './notification-kinds';

/** The bell in both headers: the unread count (polled), and the list in a popover. */
export function NotificationsBell() {
  const [open, setOpen] = useState(false);
  const { data } = useQuery(notifications.unread());
  const unread = data?.unread ?? 0;
  return (
    <Popover open={open} onOpenChange={setOpen}>
      <Tooltip>
        <TooltipTrigger asChild>
          <PopoverTrigger asChild>
            <Button
              variant="ghost"
              size="icon-sm"
              aria-label={notificationsLabel(unread)}
              className="relative"
            >
              <Bell />
              <CountDot count={unread} />
            </Button>
          </PopoverTrigger>
        </TooltipTrigger>
        <TooltipContent>Notifications</TooltipContent>
      </Tooltip>
      {/* The popover is a dialog named by its heading (the toaster's region is "Notifications" too). */}
      <PopoverContent
        align="end"
        aria-labelledby="notifications-title"
        className="w-[26rem] max-w-[calc(100vw-1rem)] p-0"
      >
        {open ? <NotificationsPanel onLeave={() => setOpen(false)} /> : null}
      </PopoverContent>
    </Popover>
  );
}

function NotificationsPanel({ onLeave }: { onLeave: () => void }) {
  const { data, isPending } = useQuery(notifications.list());
  const markAll = useMarkAllNotificationsReadMutation();
  const items = data?.items ?? [];
  const markable = items.some((item) => !item.read && item.kind !== 'access_request');
  return (
    <div className="flex max-h-[70vh] flex-col">
      <div className="flex items-center justify-between gap-2 border-b px-3 py-2">
        <h2 id="notifications-title" className="text-sm font-semibold">
          Notifications
        </h2>
        <Tooltip>
          <TooltipTrigger asChild>
            <Button
              variant="ghost"
              size="icon-xs"
              aria-label="Mark all read"
              disabled={!markable || markAll.isPending}
              onClick={() => markAll.mutate()}
            >
              <CheckCheck />
            </Button>
          </TooltipTrigger>
          <TooltipContent>Mark all read</TooltipContent>
        </Tooltip>
      </div>
      {isPending ? null : items.length === 0 ? (
        <p className="flex items-center justify-center gap-2 px-3 py-8 text-sm text-muted-foreground">
          <Bell className="size-4" aria-hidden="true" />
          Nothing yet
        </p>
      ) : (
        <ul className="custom-scrollbar min-h-0 flex-1 divide-y overflow-y-auto">
          {items.map((item) => (
            <NotificationRow key={item.id} item={item} onLeave={onLeave} />
          ))}
        </ul>
      )}
    </div>
  );
}

function headline(item: Notification): string {
  switch (item.kind) {
    case 'comment_reply':
    case 'section_comment':
    case 'suggestion_pending':
    case 'run_succeeded':
    case 'run_failed':
      return item.nodeTitle ?? item.projectTitle ?? '';
    case 'access_request':
      return item.actorName ?? '';
    default:
      return item.projectTitle ?? '';
  }
}

function NotificationRow({ item, onLeave }: { item: Notification; onLeave: () => void }) {
  const navigate = useNavigate();
  const now = useNow();
  const mark = useMarkNotificationMutation();
  const kind = NOTIFICATION_KINDS[item.kind];
  const target = notificationTarget(item);
  const role = item.role && item.role !== 'owner' ? ROLE_ICONS[item.role] : null;
  const runKind = item.runKind ? RUN_KIND_LABELS[item.runKind as RunKind] : null;
  const showProject =
    item.projectTitle && item.kind !== 'member_removed' && headline(item) !== item.projectTitle;
  const markable = item.kind !== 'access_request';
  const count = item.count ?? 1;
  // Who did it, then where (when the headline is not the project already).
  const actor = item.kind === 'access_request' ? null : (item.actorName ?? null);
  const project = showProject ? item.projectTitle : null;

  const body = (
    <>
      <span className="sr-only">
        {kind.label}
        {runKind ? ` (${runKind})` : ''}
        {item.read ? '' : ', unread'}:
      </span>{' '}
      <span className="flex min-w-0 items-center gap-1.5">
        <span
          className={cn('min-w-0 truncate text-sm', item.read ? 'font-normal' : 'font-semibold')}
        >
          {headline(item)}
        </span>{' '}
        {role ? (
          <span className="flex shrink-0 items-center gap-1 text-xs text-muted-foreground">
            <role.icon className="size-3" aria-hidden="true" />
            {role.label}
          </span>
        ) : item.role === 'owner' ? (
          <span className="shrink-0 text-xs text-muted-foreground">Owner</span>
        ) : null}{' '}
        {count > 1 ? (
          <span className="shrink-0 rounded-full bg-muted px-1.5 text-[11px] leading-4 text-muted-foreground">
            <span aria-hidden="true">{count}</span>
            <span className="sr-only">({count} times)</span>
          </span>
        ) : null}
      </span>{' '}
      {item.excerpt ? (
        <>
          <span className="line-clamp-2 text-xs text-muted-foreground">{item.excerpt}</span>{' '}
        </>
      ) : null}
      <span className="flex min-w-0 items-center gap-1 text-[11px] text-muted-foreground">
        {actor ? (
          <>
            <span className="max-w-[55%] shrink-0 truncate font-medium">{actor}</span>{' '}
          </>
        ) : null}
        {project ? (
          <>
            <span className="min-w-0 truncate">
              {actor ? '· ' : ''}
              {project}
            </span>{' '}
          </>
        ) : null}
        <time
          className="shrink-0"
          dateTime={item.createdAt}
          title={new Date(item.createdAt).toLocaleString()}
        >
          {actor || project ? '· ' : ''}
          {formatRelativeTime(item.createdAt, now) ?? ''}
        </time>
      </span>
    </>
  );

  return (
    <li
      className={cn(
        'flex items-start gap-2.5 px-3 py-2',
        // An unread line's tint takes muted text under 4.5:1 (axe, #414): darker there.
        item.read ? '' : 'bg-primary/5 [&_.text-muted-foreground]:text-foreground/75',
      )}
    >
      <Tooltip>
        <TooltipTrigger asChild>
          <span className="mt-0.5 shrink-0" aria-hidden="true">
            <kind.icon className={cn('size-4', kind.className ?? 'text-muted-foreground')} />
          </span>
        </TooltipTrigger>
        <TooltipContent>{kind.label}</TooltipContent>
      </Tooltip>
      {target ? (
        <button
          type="button"
          className="flex min-w-0 flex-1 flex-col gap-0.5 rounded-sm text-left focus-visible:ring-2 focus-visible:ring-ring/50 focus-visible:outline-none"
          onClick={() => {
            if (!item.read && markable) mark.mutate({ id: item.id, read: true });
            onLeave();
            void navigate(target);
          }}
        >
          {body}
        </button>
      ) : (
        <div className="flex min-w-0 flex-1 flex-col gap-0.5">{body}</div>
      )}
      {markable ? (
        <Tooltip>
          <TooltipTrigger asChild>
            <Button
              variant="ghost"
              size="icon-xs"
              aria-label={item.read ? 'Mark unread' : 'Mark read'}
              onClick={() => mark.mutate({ id: item.id, read: !item.read })}
            >
              <span
                aria-hidden="true"
                className={cn(
                  'size-2 rounded-full border border-primary',
                  item.read ? 'bg-transparent' : 'bg-primary',
                )}
              />
            </Button>
          </TooltipTrigger>
          <TooltipContent>{item.read ? 'Mark unread' : 'Mark read'}</TooltipContent>
        </Tooltip>
      ) : null}
    </li>
  );
}
