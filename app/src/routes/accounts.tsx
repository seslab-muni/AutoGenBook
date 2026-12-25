import { type FormEvent, useEffect, useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { createFileRoute, Link, redirect, useNavigate } from '@tanstack/react-router';
import {
  ArrowLeft,
  BookOpen,
  KeyRound,
  ShieldCheck,
  Sparkles,
  UserPlus,
  UsersRound,
} from 'lucide-react';
import { toast } from 'sonner';

import { ApiError } from '@/api/client';
import {
  accounts,
  useCreateAccountMutation,
  usePasswordLinkMutation,
  useSetAccountActiveMutation,
} from '@/api/queries/accounts';
import { auth } from '@/api/queries/auth';
import { authKeys } from '@/api/queries/keys';
import type { Account } from '@/api/types';
import { requireAuth } from '@/auth/require-auth';
import { ConfirmDialog } from '@/components/confirm-dialog';
import { AccessRequestsSection } from '@/features/accounts/components/access-requests-section';
import { UsagePanel } from '@/features/usage/usage-panel';
import { OneTimeLink } from '@/components/one-time-link';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Skeleton } from '@/components/ui/skeleton';
import { Switch } from '@/components/ui/switch';
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip';
import { initialsOf } from '@/lib/initials';
import { includesFolded } from '@/lib/text-match';
import { useDocumentTitle } from '@/lib/use-document-title';

export const Route = createFileRoute('/accounts')({
  beforeLoad: async (options) => {
    const result = await requireAuth(options);
    const me = await options.context.queryClient.ensureQueryData(auth.me());
    if (!me.isAdmin) throw redirect({ to: '/' });
    return result;
  },
  component: AccountsPage,
});

/** A link just made, shown this once at the top. */
interface Issued {
  label: string;
  token: string;
  expiresAt: string;
}

function detailOf(error: unknown): string {
  if (error instanceof ApiError) {
    if (error.problem?.code === 'account_exists') return 'An account with this e-mail exists.';
    return error.problem?.detail ?? error.message;
  }
  return 'Something went wrong.';
}

/**
 * Accounts, for administrators (issue #348). There is no mail and no self-service signup: an
 * administrator creates an account and hands its holder a one-time link that sets the password,
 * makes a new link when a password is forgotten, and deactivates accounts that should no longer
 * sign in. Administrator rights themselves come only from the CLI. Requests for an account from
 * the public page (issue #355) are approved, dismissed or deleted here.
 */
function AccountsPage() {
  useDocumentTitle('Accounts');
  const { data: me } = useQuery(auth.me());
  const { data, isPending, error: listError } = useQuery(accounts.list());
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  // Administrator rights taken away (the CLI) while this screen's guard read a cached session.
  const notAdmin = listError instanceof ApiError && listError.problem?.code === 'not_admin';
  useEffect(() => {
    if (!notAdmin) return;
    void queryClient.invalidateQueries({ queryKey: authKeys.me() });
    void navigate({ to: '/' });
  }, [notAdmin, navigate, queryClient]);
  const create = useCreateAccountMutation();
  const setActive = useSetAccountActiveMutation();
  const passwordLink = usePasswordLinkMutation();
  const [name, setName] = useState('');
  const [email, setEmail] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [issued, setIssued] = useState<Issued | null>(null);
  const [search, setSearch] = useState('');
  const [deactivating, setDeactivating] = useState<Account | null>(null);

  const items = (data?.items ?? []).filter(
    (account) =>
      !search.trim() ||
      includesFolded(account.displayName, search) ||
      includesFolded(account.email, search),
  );

  function submit(event: FormEvent) {
    event.preventDefault();
    if (!name.trim() || !email.trim()) return;
    setError(null);
    create.mutate(
      { email: email.trim(), displayName: name.trim() },
      {
        onSuccess: (made) => {
          setName('');
          setEmail('');
          setIssued({
            label: `Password link for ${made.account.email}`,
            token: made.link.token,
            expiresAt: made.link.expiresAt,
          });
        },
        onError: (failure) => setError(detailOf(failure)),
      },
    );
  }

  function newLink(account: Account) {
    passwordLink.mutate(account.id, {
      onSuccess: (link) =>
        setIssued({
          label: `Password link for ${account.email}`,
          token: link.token,
          expiresAt: link.expiresAt,
        }),
      onError: (failure) => toast.error(`Could not make a link: ${detailOf(failure)}`),
    });
  }

  function changeActive(account: Account, isActive: boolean) {
    setActive.mutate(
      { userId: account.id, isActive },
      { onError: (failure) => toast.error(detailOf(failure)) },
    );
  }

  return (
    <div className="flex h-screen flex-col overflow-hidden">
      <header className="flex h-16 shrink-0 items-center gap-3 border-b bg-background px-4 sm:px-6">
        <Tooltip>
          <TooltipTrigger asChild>
            <Button asChild variant="ghost" size="icon-sm" aria-label="Projects">
              <Link to="/">
                <ArrowLeft />
              </Link>
            </Button>
          </TooltipTrigger>
          <TooltipContent>Projects</TooltipContent>
        </Tooltip>
        <h1 className="flex items-center gap-2 text-sm font-bold text-foreground">
          <UsersRound className="size-4" aria-hidden="true" />
          Accounts
        </h1>
      </header>

      <main className="custom-scrollbar mx-auto flex w-full max-w-4xl flex-1 flex-col gap-5 overflow-y-auto p-4 sm:p-8">
        <form onSubmit={submit} className="flex flex-col gap-1.5" aria-label="New account">
          <div className="flex flex-wrap items-center gap-2">
            <Input
              value={name}
              onChange={(event) => {
                setName(event.target.value);
                setError(null);
              }}
              placeholder="Full name"
              aria-label="Name"
              autoComplete="off"
              maxLength={200}
              className="min-w-48 flex-1"
            />
            <Input
              value={email}
              onChange={(event) => {
                setEmail(event.target.value);
                setError(null);
              }}
              inputMode="email"
              placeholder="name@example.org"
              aria-label="E-mail"
              aria-invalid={error !== null || undefined}
              aria-describedby={error ? 'accounts-create-error' : undefined}
              autoComplete="off"
              className="min-w-48 flex-1"
            />
            <Tooltip>
              <TooltipTrigger asChild>
                <Button
                  type="submit"
                  size="icon"
                  aria-label="Create account"
                  disabled={create.isPending || !name.trim() || !email.trim()}
                >
                  <UserPlus />
                </Button>
              </TooltipTrigger>
              <TooltipContent>Create account</TooltipContent>
            </Tooltip>
          </div>
          {error ? (
            <p id="accounts-create-error" role="alert" className="text-xs text-destructive">
              {error}
            </p>
          ) : null}
        </form>

        {issued ? (
          <OneTimeLink
            key={issued.token}
            token={issued.token}
            expiresAt={issued.expiresAt}
            label={issued.label}
          />
        ) : null}

        <AccessRequestsSection
          onApproved={(approval) => {
            if (!approval.link) return;
            setIssued({
              label: `Password link for ${approval.account.email}`,
              token: approval.link.token,
              expiresAt: approval.link.expiresAt,
            });
          }}
        />

        <UsagePanel scope={{ kind: 'all' }} groupBy="choose" />

        <Input
          type="search"
          value={search}
          onChange={(event) => setSearch(event.target.value)}
          placeholder="Search accounts…"
          aria-label="Search accounts"
          className="max-w-sm"
        />

        {listError ? (
          <p role="alert" className="text-sm text-destructive">
            Could not load the accounts: {detailOf(listError)}
          </p>
        ) : isPending ? (
          <div className="flex flex-col gap-2">
            {['a', 'b', 'c', 'd'].map((key) => (
              <Skeleton key={key} className="h-14 w-full" />
            ))}
          </div>
        ) : (
          <ul aria-label="Accounts" className="flex flex-col divide-y rounded-lg border">
            {items.map((account) => (
              <AccountRow
                key={account.id}
                account={account}
                isMe={account.id === me?.id}
                onNewLink={() => newLink(account)}
                onActiveChange={(next) =>
                  next ? changeActive(account, true) : setDeactivating(account)
                }
              />
            ))}
            {items.length === 0 ? (
              <li className="px-3 py-4 text-sm text-muted-foreground">No account matches.</li>
            ) : null}
          </ul>
        )}
      </main>

      <ConfirmDialog
        open={deactivating !== null}
        onOpenChange={(next) => !next && setDeactivating(null)}
        title={`Deactivate ${deactivating?.displayName ?? ''}?`}
        description="They are signed out at once and cannot sign in. Their projects stay theirs."
        confirmLabel="Deactivate"
        tone="destructive"
        onConfirm={() => {
          if (deactivating) changeActive(deactivating, false);
          setDeactivating(null);
        }}
      />
    </div>
  );
}

function Marker({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <span
      role="img"
      aria-label={label}
      title={label}
      className="flex items-center gap-1 text-xs text-muted-foreground"
    >
      {children}
    </span>
  );
}

function AccountRow({
  account,
  isMe,
  onNewLink,
  onActiveChange,
}: {
  account: Account;
  isMe: boolean;
  onNewLink: () => void;
  onActiveChange: (next: boolean) => void;
}) {
  const projectsLabel = `Owns ${account.ownedProjects} project${account.ownedProjects === 1 ? '' : 's'}`;
  return (
    <li className="flex min-h-14 items-center gap-3 px-3 py-2">
      <span
        aria-hidden="true"
        className={`flex size-8 shrink-0 items-center justify-center rounded-full text-xs font-semibold ${
          account.isActive
            ? 'bg-muted text-foreground'
            : 'border border-dashed text-muted-foreground'
        }`}
      >
        {initialsOf(account.displayName)}
      </span>
      <div className={`min-w-0 flex-1 ${account.isActive ? '' : 'opacity-60'}`}>
        <p className="truncate text-sm font-medium text-foreground" title={account.displayName}>
          {account.displayName}
        </p>
        <p className="truncate text-xs text-muted-foreground" title={account.email}>
          {account.email}
        </p>
      </div>
      <div className="hidden shrink-0 items-center gap-3 sm:flex">
        {account.isAdmin ? (
          <Marker label="Administrator">
            <ShieldCheck className="size-4" aria-hidden="true" />
          </Marker>
        ) : null}
        {account.hasLlmKey ? (
          <Marker label="Has their own LLM key">
            <Sparkles className="size-4" aria-hidden="true" />
          </Marker>
        ) : null}
        <Marker label={projectsLabel}>
          <BookOpen className="size-4" aria-hidden="true" />
          {account.ownedProjects}
        </Marker>
      </div>
      <Tooltip>
        <TooltipTrigger asChild>
          <Button
            type="button"
            variant="ghost"
            size="icon-sm"
            aria-label={`New password link for ${account.displayName}`}
            aria-disabled={!account.isActive || undefined}
            className={account.isActive ? undefined : 'opacity-50'}
            onClick={account.isActive ? onNewLink : undefined}
          >
            <KeyRound />
          </Button>
        </TooltipTrigger>
        <TooltipContent>
          {account.isActive ? 'New password link' : 'Reactivate the account first'}
        </TooltipContent>
      </Tooltip>
      <Tooltip>
        {/* The trigger is a wrapper, not the switch: Radix Tooltip writes its own `data-state`
            (closed / delayed-open) onto its child, which replaced the switch's checked /
            unchecked and left an active account's switch without its track colour. */}
        <TooltipTrigger asChild>
          <span className="inline-flex">
            <Switch
              checked={account.isActive}
              aria-disabled={isMe || undefined}
              className={isMe ? 'opacity-50' : undefined}
              onCheckedChange={isMe ? undefined : onActiveChange}
              aria-label={`${account.displayName} can sign in`}
            />
          </span>
        </TooltipTrigger>
        <TooltipContent>
          {isMe ? 'You cannot deactivate yourself' : account.isActive ? 'Active' : 'Deactivated'}
        </TooltipContent>
      </Tooltip>
    </li>
  );
}
