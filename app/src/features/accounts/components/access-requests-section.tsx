import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { CircleCheck, CircleX, Inbox, ListFilter, Trash2, UserCheck, X } from 'lucide-react';
import { toast } from 'sonner';

import { ApiError } from '@/api/client';
import {
  accessRequests,
  useApproveAccessRequestMutation,
  useDeleteAccessRequestMutation,
  useDeleteAccessRequestsMutation,
  useDismissAccessRequestMutation,
} from '@/api/queries/accounts';
import type { AccessRequest, AccessRequestApproval } from '@/api/types';
import { ConfirmDialog } from '@/components/confirm-dialog';
import { Button } from '@/components/ui/button';
import { ToggleGroup, ToggleGroupItem } from '@/components/ui/toggle-group';
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip';
import { initialsOf } from '@/lib/initials';
import { untilText } from '@/lib/until-text';

type Shown = 'new' | 'all';

function detailOf(error: unknown): string {
  if (error instanceof ApiError) return error.problem?.detail ?? error.message;
  return 'Something went wrong.';
}

function IconAction({
  label,
  onClick,
  busy = false,
  children,
}: {
  label: string;
  onClick: () => void;
  busy?: boolean;
  children: React.ReactNode;
}) {
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <Button
          type="button"
          variant="ghost"
          size="icon-sm"
          aria-label={label}
          aria-disabled={busy || undefined}
          className={busy ? 'opacity-50' : undefined}
          onClick={busy ? undefined : onClick}
        >
          {children}
        </Button>
      </TooltipTrigger>
      <TooltipContent>{label}</TooltipContent>
    </Tooltip>
  );
}

/**
 * Requests for an account from the public page (issue #355), for administrators. Approving one
 * creates the account and hands back its one-time password link (`onApproved`), as "create
 * account" does; an address that has an account by then is approved with it. Dismissed requests
 * stay (and can still be approved); new and dismissed ones can be deleted for good. Every text a
 * stranger typed is rendered as text.
 */
export function AccessRequestsSection({
  onApproved,
}: {
  onApproved: (approval: AccessRequestApproval) => void;
}) {
  const { data } = useQuery(accessRequests.list());
  const approve = useApproveAccessRequestMutation();
  const dismiss = useDismissAccessRequestMutation();
  const remove = useDeleteAccessRequestMutation();
  const removeAll = useDeleteAccessRequestsMutation();
  const [deletingAll, setDeletingAll] = useState(false);
  const [shown, setShown] = useState<Shown>('new');
  const [deleting, setDeleting] = useState<AccessRequest | null>(null);

  const all = data?.items ?? [];
  if (all.length === 0) return null;
  const items = shown === 'new' ? all.filter((item) => item.status === 'new') : all;
  const deletable = items.filter((item) => item.status !== 'approved');
  const busyId = [approve, dismiss, remove].find((m) => m.isPending)?.variables;

  return (
    <section aria-labelledby="access-requests-heading" className="flex flex-col gap-2">
      <div className="flex items-center gap-2">
        <h2
          id="access-requests-heading"
          className="mr-auto flex items-center gap-2 text-sm font-semibold text-foreground"
        >
          <Inbox className="size-4" aria-hidden="true" />
          Access requests
          {data && data.newCount > 0 ? (
            <span
              aria-label={`${data.newCount} new`}
              className="rounded-full bg-primary px-1.5 text-[11px] leading-5 font-semibold text-primary-foreground"
            >
              {data.newCount}
            </span>
          ) : null}
        </h2>
        {deletable.length > 1 ? (
          <IconAction
            label={`Delete ${deletable.length} requests`}
            busy={removeAll.isPending}
            onClick={() => setDeletingAll(true)}
          >
            <Trash2 />
          </IconAction>
        ) : null}
        <ToggleGroup
          aria-label="Show"
          value={shown}
          onValueChange={(next) => setShown(next as Shown)}
          className="h-7"
        >
          <Tooltip>
            <TooltipTrigger asChild>
              <ToggleGroupItem value="new" aria-label="New" className="px-2">
                <Inbox className="size-3.5" />
              </ToggleGroupItem>
            </TooltipTrigger>
            <TooltipContent>New</TooltipContent>
          </Tooltip>
          <Tooltip>
            <TooltipTrigger asChild>
              <ToggleGroupItem value="all" aria-label="All" className="px-2">
                <ListFilter className="size-3.5" />
              </ToggleGroupItem>
            </TooltipTrigger>
            <TooltipContent>All</TooltipContent>
          </Tooltip>
        </ToggleGroup>
      </div>
      <ul
        aria-label="Access requests"
        className="custom-scrollbar flex max-h-[min(50vh,28rem)] flex-col divide-y overflow-y-auto rounded-lg border"
      >
        {items.map((item) => (
          <RequestRow
            key={item.id}
            request={item}
            busy={busyId === item.id}
            onApprove={() =>
              approve.mutate(item.id, {
                onSuccess: (approval) => {
                  if (approval.accountExisted) {
                    toast.info(`${approval.account.email} has an account already.`);
                  }
                  onApproved(approval);
                },
                onError: (failure) => toast.error(`Could not approve: ${detailOf(failure)}`),
              })
            }
            onDismiss={() =>
              dismiss.mutate(item.id, {
                onError: (failure) => toast.error(`Could not dismiss: ${detailOf(failure)}`),
              })
            }
            onDelete={() => setDeleting(item)}
          />
        ))}
        {items.length === 0 ? (
          <li className="px-3 py-4 text-sm text-muted-foreground">No new requests.</li>
        ) : null}
      </ul>
      <ConfirmDialog
        open={deletingAll}
        onOpenChange={setDeletingAll}
        title={`Delete ${deletable.length} requests?`}
        confirmLabel="Delete"
        tone="destructive"
        onConfirm={() => {
          removeAll.mutate(shown === 'new' ? ['new'] : ['new', 'dismissed'], {
            onError: (failure) => toast.error(`Could not delete: ${detailOf(failure)}`),
          });
          setDeletingAll(false);
        }}
      />
      <ConfirmDialog
        open={deleting !== null}
        onOpenChange={(next) => !next && setDeleting(null)}
        title={`Delete the request from ${deleting?.displayName ?? ''}?`}
        confirmLabel="Delete"
        tone="destructive"
        onConfirm={() => {
          if (deleting) {
            remove.mutate(deleting.id, {
              onError: (failure) => toast.error(`Could not delete: ${detailOf(failure)}`),
            });
          }
          setDeleting(null);
        }}
      />
    </section>
  );
}

function RequestRow({
  request,
  busy,
  onApprove,
  onDismiss,
  onDelete,
}: {
  request: AccessRequest;
  busy: boolean;
  onApprove: () => void;
  onDismiss: () => void;
  onDelete: () => void;
}) {
  const decided = request.status !== 'new';
  const asked = `Asked ${untilText(request.createdAt)}`;
  return (
    <li className="flex min-h-14 shrink-0 items-center gap-3 px-3 py-2">
      <span
        aria-hidden="true"
        className={`flex size-8 shrink-0 items-center justify-center rounded-full text-xs font-semibold ${
          decided ? 'border border-dashed text-muted-foreground' : 'bg-muted text-foreground'
        }`}
      >
        {initialsOf(request.displayName)}
      </span>
      <div className={`min-w-0 flex-1 ${decided ? 'opacity-70' : ''}`}>
        <p className="truncate text-sm font-medium text-foreground" title={request.displayName}>
          {request.displayName}
        </p>
        <p className="truncate text-xs text-muted-foreground" title={request.email}>
          {request.email}
        </p>
        {request.note ? (
          <p className="line-clamp-2 text-xs break-words text-foreground/80" title={request.note}>
            {request.note}
          </p>
        ) : null}
      </div>
      <time
        dateTime={request.createdAt}
        title={asked}
        className="hidden shrink-0 text-xs text-muted-foreground sm:block"
      >
        {untilText(request.createdAt)}
      </time>
      {request.status === 'approved' ? (
        <span
          role="img"
          aria-label={`Approved ${untilText(request.decidedAt ?? request.createdAt)}`}
          title={`Approved ${untilText(request.decidedAt ?? request.createdAt)}`}
          className="flex size-8 shrink-0 items-center justify-center text-emerald-700 dark:text-emerald-400"
        >
          <CircleCheck className="size-4" aria-hidden="true" />
        </span>
      ) : (
        <>
          {request.status === 'dismissed' ? (
            <span
              role="img"
              aria-label={`Dismissed ${untilText(request.decidedAt ?? request.createdAt)}`}
              title={`Dismissed ${untilText(request.decidedAt ?? request.createdAt)}`}
              className="flex size-8 shrink-0 items-center justify-center text-muted-foreground"
            >
              <CircleX className="size-4" aria-hidden="true" />
            </span>
          ) : null}
          <IconAction label={`Approve ${request.displayName}`} busy={busy} onClick={onApprove}>
            <UserCheck />
          </IconAction>
          {request.status === 'new' ? (
            <IconAction label={`Dismiss ${request.displayName}`} busy={busy} onClick={onDismiss}>
              <X />
            </IconAction>
          ) : null}
          <IconAction
            label={`Delete the request from ${request.displayName}`}
            busy={busy}
            onClick={onDelete}
          >
            <Trash2 />
          </IconAction>
        </>
      )}
    </li>
  );
}
