import { useRef, useState, type FormEvent } from 'react';
import { useQuery } from '@tanstack/react-query';
import { useNavigate } from '@tanstack/react-router';
import { Clock, Crown, Link2, LogOut, UserPlus, Users, UserX, X } from 'lucide-react';
import { toast } from 'sonner';

import { ApiError } from '@/api/client';
import { auth } from '@/api/queries/auth';
import {
  invites as inviteQueries,
  members as memberQueries,
  useAddMemberMutation,
  useCreateInviteMutation,
  useLeaveProjectMutation,
  useRemoveMemberMutation,
  useRevokeInviteMutation,
  useTransferProjectMutation,
  useUpdateMemberMutation,
} from '@/api/queries/members';
import type { Invite, InviteDomain, Member, MemberRole } from '@/api/types';
import { ConfirmDialog } from '@/components/confirm-dialog';
import { OneTimeLink } from '@/components/one-time-link';
import { Button } from '@/components/ui/button';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import { Input } from '@/components/ui/input';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select';
import { Skeleton } from '@/components/ui/skeleton';
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip';
import { ROLE_ICONS, useProjectAccess } from '@/features/projects/access';
import { admitsEmail, domainList } from '@/lib/email-domains';
import { initialsOf } from '@/lib/initials';
import { untilText } from '@/lib/until-text';
import { useUiStore } from '@/stores/ui-store';

const MEMBER_ROLES: readonly MemberRole[] = ['editor', 'reviewer', 'reader'];

/** Issue #355: what an invite outside the deployment's domains is told. */
function domainError(domains: readonly InviteDomain[]): string {
  return `Invites are only for addresses at ${domainList(domains)}.`;
}

/** What an add can be refused with, said where the e-mail is typed. */
function addError(error: unknown, domains: readonly InviteDomain[]): string {
  const code = error instanceof ApiError ? error.problem?.code : undefined;
  if (code === 'user_not_found') return 'No active account has this e-mail.';
  if (code === 'already_member') return 'Already a member.';
  if (code === 'already_owner') return 'That is the owner.';
  if (code === 'email_domain_not_allowed' && domains.length > 0) return domainError(domains);
  return detailOf(error);
}

/** A link just made, shown this once under the form. */
interface Issued {
  email: string;
  token: string;
  expiresAt: string;
}

/** The API's own explanation of a refusal, for a toast. */
function detailOf(error: unknown): string {
  if (error instanceof ApiError) return error.problem?.detail ?? error.message;
  return error instanceof Error ? error.message : 'Something went wrong.';
}

/** An icon button with its name as tooltip. `unavailable` keeps it focusable (so the tooltip,
 * which says why, is reachable by keyboard) but does nothing. */
function IconButton({
  label,
  onClick,
  unavailable = false,
  children,
}: {
  label: string;
  onClick: () => void;
  unavailable?: boolean;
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
          aria-disabled={unavailable || undefined}
          className={unavailable ? 'opacity-50' : undefined}
          onClick={unavailable ? undefined : onClick}
        >
          {children}
        </Button>
      </TooltipTrigger>
      <TooltipContent>{label}</TooltipContent>
    </Tooltip>
  );
}

/**
 * The project's owner and members (issue #341). Every member sees the list; the owner changes
 * roles, removes members and hands the project over (the previous owner becomes an editor);
 * anyone else may leave. The owner brings people in by e-mail: where the deployment uses invite
 * links (issue #348, the default) the form makes one - the same whether or not the e-mail has an
 * account - and the owner hands it over; otherwise it adds an existing account directly.
 */
export function MembersDialog({ projectId }: { projectId: string }) {
  const activeModal = useUiStore((state) => state.activeModal);
  const closeModal = useUiStore((state) => state.closeModal);
  const open = activeModal === 'members';
  const { can } = useProjectAccess();
  const { data: me } = useQuery(auth.me());
  const { data, isPending } = useQuery({ ...memberQueries.list(projectId), enabled: open });
  const add = useAddMemberMutation(projectId);
  const invite = useCreateInviteMutation(projectId);
  const revoke = useRevokeInviteMutation(projectId);
  const update = useUpdateMemberMutation(projectId);
  const remove = useRemoveMemberMutation(projectId);
  const transfer = useTransferProjectMutation(projectId);
  const navigate = useNavigate();
  const leaveMutation = useLeaveProjectMutation(projectId, () => {
    closeModal();
    return navigate({ to: '/' });
  });
  const emailField = useRef<HTMLInputElement>(null);
  const listRef = useRef<HTMLUListElement>(null);
  /** After a row's own control went away with it (removed, handed over): keep the focus here. */
  function focusAfterRowChange() {
    requestAnimationFrame(() => (emailField.current ?? listRef.current)?.focus());
  }

  const [email, setEmail] = useState('');
  const [role, setRole] = useState<MemberRole>('reader');
  const [error, setError] = useState<string | null>(null);
  const [removing, setRemoving] = useState<Member | null>(null);
  const [handingOver, setHandingOver] = useState<Member | null>(null);
  const [leaving, setLeaving] = useState(false);
  const [issued, setIssued] = useState<Issued | null>(null);

  const manage = can.share;
  const people = data?.items ?? [];
  const inviting = manage && data?.invitesEnabled === true;
  const inviteDomains = data?.inviteDomains ?? [];
  const { data: pendingData } = useQuery({
    ...inviteQueries.list(projectId),
    enabled: open && inviting,
  });
  const pending = pendingData?.items ?? [];
  const busy = add.isPending || invite.isPending;

  // A link is shown once: closing the dialog forgets it (adjusting state during render).
  const [wasOpen, setWasOpen] = useState(open);
  if (open !== wasOpen) {
    setWasOpen(open);
    if (!open) setIssued(null);
  }

  function submit(event: FormEvent) {
    event.preventDefault();
    const address = email.trim();
    if (!address) return;
    setError(null);
    setIssued(null);
    if (inviting) {
      if (!admitsEmail(address, inviteDomains)) {
        setError(domainError(inviteDomains));
        return;
      }
      invite.mutate(
        { email: address, role },
        {
          onSuccess: (made) => {
            setEmail('');
            setIssued({
              email: made.invite.email,
              token: made.token,
              expiresAt: made.invite.expiresAt,
            });
          },
          onError: (failure) => setError(addError(failure, inviteDomains)),
        },
      );
      return;
    }
    add.mutate(
      { email: address, role },
      {
        onSuccess: () => setEmail(''),
        onError: (failure) => setError(addError(failure, inviteDomains)),
      },
    );
  }

  function leave() {
    if (!me) return;
    leaveMutation.mutate(me.id, {
      onError: (failure) => toast.error(`Could not leave: ${detailOf(failure)}`),
    });
  }

  return (
    <>
      <Dialog open={open} onOpenChange={(next) => !next && closeModal()}>
        <DialogContent className="sm:max-w-xl">
          <DialogHeader>
            <DialogTitle className="flex items-center gap-2">
              <Users className="size-4" aria-hidden="true" />
              Members
            </DialogTitle>
            <DialogDescription className="sr-only">
              The project&apos;s owner and members, with their roles.
            </DialogDescription>
          </DialogHeader>

          {manage ? (
            <form onSubmit={submit} className="flex flex-col gap-1.5">
              <div className="flex items-center gap-2">
                <Input
                  ref={emailField}
                  inputMode="email"
                  value={email}
                  onChange={(event) => {
                    setEmail(event.target.value);
                    setError(null);
                  }}
                  placeholder={`name@${(inviting && inviteDomains[0]?.domain) || 'example.org'}`}
                  aria-label="E-mail"
                  aria-invalid={error !== null || undefined}
                  aria-describedby={error ? 'members-add-error' : undefined}
                  autoComplete="off"
                  className="min-w-0 flex-1"
                />
                <Select value={role} onValueChange={(value) => setRole(value as MemberRole)}>
                  <SelectTrigger aria-label="Role" className="w-32">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    {MEMBER_ROLES.map((value) => (
                      <SelectItem key={value} value={value}>
                        {ROLE_ICONS[value].label}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
                <Tooltip>
                  <TooltipTrigger asChild>
                    <Button
                      type="submit"
                      size="icon"
                      aria-label={inviting ? 'Make an invite link' : 'Add member'}
                      disabled={busy || !data || !email.trim()}
                    >
                      {inviting ? <Link2 /> : <UserPlus />}
                    </Button>
                  </TooltipTrigger>
                  <TooltipContent>{inviting ? 'Make an invite link' : 'Add member'}</TooltipContent>
                </Tooltip>
              </div>
              {error ? (
                <p id="members-add-error" role="alert" className="text-xs text-destructive">
                  {error}
                </p>
              ) : null}
            </form>
          ) : null}

          {issued ? (
            <OneTimeLink
              key={issued.token}
              token={issued.token}
              expiresAt={issued.expiresAt}
              label={`Invite link for ${issued.email}`}
            />
          ) : null}

          {isPending ? (
            <div className="flex flex-col gap-2">
              {['a', 'b', 'c'].map((key) => (
                <Skeleton key={key} className="h-12 w-full" />
              ))}
            </div>
          ) : (
            <ul
              ref={listRef}
              tabIndex={-1}
              aria-label="People in this project"
              className="custom-scrollbar -mx-2 flex max-h-[min(60vh,32rem)] flex-col overflow-y-auto"
            >
              {people.map((person) => {
                const isOwner = person.role === 'owner';
                const isMe = person.userId === me?.id;
                const memberRole = isOwner ? null : ROLE_ICONS[person.role as MemberRole];
                const RoleIcon = memberRole?.icon ?? Crown;
                const roleLabel = memberRole?.label ?? 'Owner';
                return (
                  <li
                    key={person.userId}
                    className="flex min-h-12 items-center gap-3 rounded-md px-2 py-1.5 hover:bg-muted/40"
                  >
                    <span
                      aria-hidden="true"
                      className="flex size-8 shrink-0 items-center justify-center rounded-full bg-muted text-xs font-semibold text-foreground"
                    >
                      {initialsOf(person.displayName)}
                    </span>
                    <div className="min-w-0 flex-1">
                      <p
                        className="flex items-center gap-1.5 truncate text-sm font-medium text-foreground"
                        title={person.displayName}
                      >
                        <span className="truncate">{person.displayName}</span>
                        {!person.isActive ? (
                          <UserX
                            role="img"
                            aria-label="Deactivated account"
                            className="size-3.5 shrink-0 text-muted-foreground"
                          />
                        ) : null}
                      </p>
                      <p className="truncate text-xs text-muted-foreground" title={person.email}>
                        {person.email}
                      </p>
                    </div>
                    {manage && !isOwner && !isMe ? (
                      <>
                        <Select
                          value={person.role}
                          onValueChange={(value) =>
                            update.mutate(
                              { userId: person.userId, role: value as MemberRole },
                              {
                                onError: (failure) =>
                                  toast.error(`Could not change the role: ${detailOf(failure)}`),
                              },
                            )
                          }
                        >
                          <SelectTrigger
                            aria-label={`Role of ${person.displayName}`}
                            className="h-8 w-28 shrink-0"
                          >
                            <SelectValue />
                          </SelectTrigger>
                          <SelectContent>
                            {MEMBER_ROLES.map((value) => (
                              <SelectItem key={value} value={value}>
                                {ROLE_ICONS[value].label}
                              </SelectItem>
                            ))}
                          </SelectContent>
                        </Select>
                        {can.transfer ? (
                          <IconButton
                            label={
                              person.isActive
                                ? `Make ${person.displayName} the owner`
                                : `${person.displayName}'s account is deactivated: it cannot own the project`
                            }
                            unavailable={!person.isActive}
                            onClick={() => setHandingOver(person)}
                          >
                            <Crown />
                          </IconButton>
                        ) : null}
                        <IconButton
                          label={`Remove ${person.displayName}`}
                          onClick={() => setRemoving(person)}
                        >
                          <X />
                        </IconButton>
                      </>
                    ) : (
                      <>
                        <span
                          role="img"
                          aria-label={roleLabel}
                          title={roleLabel}
                          className="flex size-8 shrink-0 items-center justify-center text-muted-foreground"
                        >
                          <RoleIcon
                            className={isOwner ? 'size-4 fill-current text-amber-700' : 'size-4'}
                            aria-hidden="true"
                          />
                        </span>
                        {isMe && !isOwner ? (
                          <IconButton label="Leave project" onClick={() => setLeaving(true)}>
                            <LogOut />
                          </IconButton>
                        ) : null}
                      </>
                    )}
                  </li>
                );
              })}
              {pending.map((item) => (
                <PendingInvite
                  key={item.id}
                  invite={item}
                  revoking={revoke.isPending && revoke.variables === item.id}
                  onRevoke={() =>
                    revoke.mutate(item.id, {
                      onSuccess: () => {
                        if (issued?.email === item.email) setIssued(null);
                        focusAfterRowChange();
                      },
                      onError: (failure) => toast.error(`Could not revoke: ${detailOf(failure)}`),
                    })
                  }
                />
              ))}
            </ul>
          )}
        </DialogContent>
      </Dialog>

      <ConfirmDialog
        open={removing !== null}
        onOpenChange={(next) => !next && setRemoving(null)}
        title={`Remove ${removing?.displayName ?? ''}?`}
        confirmLabel="Remove"
        tone="destructive"
        onConfirm={() => {
          if (!removing) return;
          remove.mutate(removing.userId, {
            onSuccess: focusAfterRowChange,
            onError: (failure) => toast.error(`Could not remove: ${detailOf(failure)}`),
          });
          setRemoving(null);
        }}
      />
      <ConfirmDialog
        open={handingOver !== null}
        onOpenChange={(next) => !next && setHandingOver(null)}
        title={`Make ${handingOver?.displayName ?? ''} the owner?`}
        description="You become an editor."
        confirmLabel="Make owner"
        tone="warning"
        onConfirm={() => {
          if (!handingOver) return;
          transfer.mutate(handingOver.userId, {
            onSuccess: focusAfterRowChange,
            onError: (failure) =>
              toast.error(`Could not hand the project over: ${detailOf(failure)}`),
          });
          setHandingOver(null);
        }}
      />
      <ConfirmDialog
        open={leaving}
        onOpenChange={setLeaving}
        title="Leave this project?"
        confirmLabel="Leave"
        tone="destructive"
        onConfirm={() => {
          setLeaving(false);
          leave();
        }}
      />
    </>
  );
}

/** An invite not used yet: who for, which role, until when; the owner may revoke it. */
function PendingInvite({
  invite,
  revoking,
  onRevoke,
}: {
  invite: Invite;
  revoking: boolean;
  onRevoke: () => void;
}) {
  const role = ROLE_ICONS[invite.role as MemberRole];
  const RoleIcon = role.icon;
  return (
    <li className="flex min-h-12 items-center gap-3 rounded-md px-2 py-1.5 hover:bg-muted/40">
      <span
        role="img"
        aria-label="Invited, not joined yet"
        title="Invited, not joined yet"
        className="flex size-8 shrink-0 items-center justify-center rounded-full border border-dashed text-muted-foreground"
      >
        <Clock className="size-3.5" aria-hidden="true" />
      </span>
      <div className="min-w-0 flex-1">
        <p className="truncate text-sm text-foreground" title={invite.email}>
          {invite.email}
        </p>
        <p className="truncate text-xs text-muted-foreground">
          until {untilText(invite.expiresAt)}
        </p>
      </div>
      <span
        role="img"
        aria-label={role.label}
        title={role.label}
        className="flex size-8 shrink-0 items-center justify-center text-muted-foreground"
      >
        <RoleIcon className="size-4" aria-hidden="true" />
      </span>
      <IconButton
        label={`Revoke the invite for ${invite.email}`}
        unavailable={revoking}
        onClick={onRevoke}
      >
        <X />
      </IconButton>
    </li>
  );
}
