import { type FormEvent, useEffect, useRef, useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { createFileRoute, useNavigate } from '@tanstack/react-router';
import { AlertTriangle, Link2Off, RotateCw } from 'lucide-react';

import { ApiError } from '@/api/client';
import { useJoinLookupMutation, useJoinMutation } from '@/api/queries/accounts';
import { auth } from '@/api/queries/auth';
import { authKeys } from '@/api/queries/keys';
import type { JoinInfo } from '@/api/types';
import { signOut } from '@/auth/session';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';
import { Input } from '@/components/ui/input';
import { Skeleton } from '@/components/ui/skeleton';
import { ROLE_ICONS } from '@/features/projects/access';
import { useDocumentTitle } from '@/lib/use-document-title';

/** Where the token waits while its holder signs in - and only then: never in a URL the server
 * could log, and gone as soon as it is read back. */
const PENDING_TOKEN = 'autogenbook.join-token';
const MIN_PASSWORD = 10;

/** This page load's token: StrictMode runs the state initializer twice, and the second run must
 * find the token the first one took out of the address bar. Cleared when the page goes away. */
let pageToken: string | null = null;

/** The token from `/join#<token>` (then removed from the address bar, keeping the router's
 * history state), else the one kept across a sign-in (then removed from storage). */
function takeToken(): string {
  const fromHash = window.location.hash.replace(/^#/, '');
  if (fromHash) {
    pageToken = fromHash;
    window.history.replaceState(window.history.state, '', window.location.pathname);
    return fromHash;
  }
  if (pageToken) return pageToken;
  pageToken = window.sessionStorage.getItem(PENDING_TOKEN);
  window.sessionStorage.removeItem(PENDING_TOKEN);
  return pageToken ?? '';
}

function forgetToken(): void {
  pageToken = null;
  window.sessionStorage.removeItem(PENDING_TOKEN);
}

function problemOf(error: unknown) {
  return error instanceof ApiError ? error : undefined;
}

/** What a refusal means, in a few words; the API's own detail otherwise. */
function problemText(error: unknown): string {
  const failure = problemOf(error);
  if (failure?.status === 429) return 'Too many attempts; wait a minute and try again.';
  switch (failure?.problem?.code) {
    case 'password_too_short':
      return `The password needs at least ${MIN_PASSWORD} characters.`;
    case 'password_required':
      return 'Choose a password.';
    case 'name_and_password_required':
      return 'Fill in your name and a password.';
    case 'account_exists':
      return 'This e-mail has an account now: sign in with it and open the link again.';
  }
  return failure?.problem?.detail ?? 'Could not reach the server; try again.';
}

export const Route = createFileRoute('/join')({ component: JoinPage });

/**
 * The public end of a one-time link (issue #348). A password link sets the account's password;
 * an invite either creates the account (the e-mail is the invite's) or, for an e-mail that has
 * one, adds it to the project once its holder is signed in as that account.
 */
function JoinPage() {
  useDocumentTitle('Join');
  const [token] = useState(takeToken);
  const [dead, setDead] = useState(!token);
  const lookup = useJoinLookupMutation();
  const started = useRef(false);
  useEffect(() => {
    if (started.current || !token) return;
    started.current = true;
    lookup.mutate(token);
  }, [lookup, token]);
  useEffect(() => () => void (pageToken = null), []);

  const lookupDead = problemOf(lookup.error)?.problem?.code === 'link_invalid';
  useEffect(() => {
    if (dead || lookupDead) forgetToken();
  }, [dead, lookupDead]);

  let body: React.ReactNode;
  if (dead || lookupDead) {
    body = <Unusable />;
  } else if (lookup.isError) {
    body = (
      <>
        <CardHeader>
          <CardTitle>
            <h1>Join</h1>
          </CardTitle>
        </CardHeader>
        <CardContent className="space-y-4">
          <p role="alert" className="text-sm text-muted-foreground">
            {problemText(lookup.error)}
          </p>
          <Button variant="outline" className="w-full" onClick={() => lookup.mutate(token)}>
            <RotateCw aria-hidden="true" />
            Try again
          </Button>
        </CardContent>
      </>
    );
  } else if (!lookup.data) {
    body = (
      <div className="flex flex-col gap-3 p-6" aria-busy="true">
        <Skeleton className="h-5 w-2/3" />
        <Skeleton className="h-9 w-full" />
        <Skeleton className="h-9 w-full" />
      </div>
    );
  } else {
    body = (
      <JoinForm
        token={token}
        info={lookup.data}
        onDead={() => setDead(true)}
        onRecheck={() => lookup.mutate(token)}
      />
    );
  }

  return (
    <main className="flex h-screen items-center justify-center p-8">
      <Card className="w-full max-w-sm">{body}</Card>
    </main>
  );
}

function Unusable() {
  return (
    <>
      <CardHeader>
        <CardTitle>
          <h1 className="flex items-center gap-2">
            <Link2Off className="size-4" aria-hidden="true" />
            This link no longer works
          </h1>
        </CardTitle>
      </CardHeader>
      <CardContent className="text-sm text-muted-foreground">
        It was used, replaced, revoked or has expired. Ask whoever sent it for a new one.
      </CardContent>
    </>
  );
}

function Field({ id, label, children }: { id: string; label: string; children: React.ReactNode }) {
  return (
    <div className="space-y-1.5">
      <label htmlFor={id} className="text-xs font-semibold text-foreground">
        {label}
      </label>
      {children}
    </div>
  );
}

function JoinForm({
  token,
  info,
  onDead,
  onRecheck,
}: {
  token: string;
  info: JoinInfo;
  onDead: () => void;
  onRecheck: () => void;
}) {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const join = useJoinMutation();
  const { data: me, isPending: checkingSession } = useQuery({ ...auth.me(), retry: false });
  const [name, setName] = useState('');
  const [password, setPassword] = useState('');
  const isInvite = info.kind === 'invite';
  const needsAccount = isInvite && !info.accountExists;
  const role = info.role ? ROLE_ICONS[info.role as keyof typeof ROLE_ICONS] : null;
  const code = problemOf(join.error)?.problem?.code;

  /** Off to sign in (or out first), and back here: only now is the token kept, for that trip. */
  function leaveToSignIn(signedInAsSomeoneElse: boolean) {
    window.sessionStorage.setItem(PENDING_TOKEN, token);
    if (signedInAsSomeoneElse) signOut('/join');
    else void navigate({ to: '/login', search: { redirect: '/join' } });
  }

  function submit(event: FormEvent) {
    event.preventDefault();
    join.mutate(
      isInvite
        ? needsAccount
          ? { token, displayName: name.trim(), password }
          : { token }
        : { token, password },
      {
        onSuccess: (joined) => {
          forgetToken();
          void navigate(
            joined.projectId
              ? { to: '/p/$projectId', params: { projectId: joined.projectId } }
              : { to: '/' },
          );
        },
        onError: (failure) => {
          const refused = problemOf(failure)?.problem?.code;
          if (refused === 'link_invalid') onDead();
          // The session ended meanwhile, or the e-mail got an account: ask again what to do.
          if (refused === 'sign_in_required' || refused === 'account_exists') {
            // Reset, not invalidate: a refetch that 401s would keep the stale user on screen.
            void queryClient.resetQueries({ queryKey: authKeys.me() });
            onRecheck();
          }
        },
      },
    );
  }

  const error = join.isError && code !== 'link_invalid' ? problemText(join.error) : null;
  const title = isInvite ? `Join ${info.projectTitle ?? 'a project'}` : 'Set your password';

  // An invite for an existing account is used from that account's own session.
  if (isInvite && !needsAccount) {
    if (checkingSession) {
      return (
        <CardContent className="pt-6">
          <Skeleton className="h-9 w-full" />
        </CardContent>
      );
    }
    if (!me || me.email !== info.email) {
      return (
        <>
          <CardHeader>
            <CardTitle>
              <h1>{title}</h1>
            </CardTitle>
          </CardHeader>
          <CardContent className="space-y-4 text-sm">
            <p className="text-muted-foreground">
              This invite is for <span className="font-medium text-foreground">{info.email}</span>
              {me ? (
                <>
                  ; you are signed in as{' '}
                  <span className="font-medium text-foreground">{me.email}</span>.
                </>
              ) : (
                '. Sign in with that account to join.'
              )}
            </p>
            <Button className="w-full" onClick={() => leaveToSignIn(Boolean(me))}>
              {me ? 'Sign out' : 'Sign in'}
            </Button>
          </CardContent>
        </>
      );
    }
  }

  const passwordInvalid = code === 'password_too_short' || code === 'password_required';
  return (
    <>
      <CardHeader>
        <CardTitle>
          <h1>{title}</h1>
        </CardTitle>
        {role ? (
          <p className="flex items-center gap-1.5 text-xs text-muted-foreground">
            <role.icon className="size-3.5" aria-hidden="true" />
            {role.label}
          </p>
        ) : null}
      </CardHeader>
      <CardContent>
        <form className="space-y-4" onSubmit={submit}>
          <Field id="join-email" label="Email">
            <Input
              id="join-email"
              type="email"
              value={info.email}
              readOnly
              autoComplete="username"
            />
          </Field>
          {needsAccount ? (
            <Field id="join-name" label="Name">
              <Input
                id="join-name"
                value={name}
                onChange={(event) => setName(event.target.value)}
                autoComplete="name"
                maxLength={200}
                required
                aria-invalid={code === 'name_and_password_required' || undefined}
                disabled={join.isPending}
              />
            </Field>
          ) : null}
          {isInvite && !needsAccount ? null : (
            <Field id="join-password" label="Password">
              <Input
                id="join-password"
                type="password"
                value={password}
                onChange={(event) => setPassword(event.target.value)}
                autoComplete="new-password"
                minLength={MIN_PASSWORD}
                required
                aria-invalid={passwordInvalid || undefined}
                aria-describedby="join-password-hint"
                disabled={join.isPending}
              />
              <p id="join-password-hint" className="text-xs text-muted-foreground">
                At least {MIN_PASSWORD} characters.
              </p>
            </Field>
          )}
          {error ? (
            <div
              role="alert"
              className="flex items-start gap-2 rounded-lg border border-destructive/30 bg-destructive/5 p-3 text-xs text-destructive"
            >
              <AlertTriangle className="mt-0.5 size-3.5 shrink-0" aria-hidden="true" />
              <span>{error}</span>
            </div>
          ) : null}
          <Button type="submit" className="w-full" disabled={join.isPending}>
            {isInvite ? 'Join' : 'Set password'}
          </Button>
        </form>
      </CardContent>
    </>
  );
}
