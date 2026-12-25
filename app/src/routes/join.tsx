import { type FormEvent, useEffect, useRef, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { createFileRoute, useNavigate } from '@tanstack/react-router';
import { AlertTriangle, Link2Off } from 'lucide-react';

import { ApiError } from '@/api/client';
import { useJoinLookupMutation, useJoinMutation } from '@/api/queries/accounts';
import { auth } from '@/api/queries/auth';
import type { JoinInfo } from '@/api/types';
import { signOut } from '@/auth/session';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';
import { Input } from '@/components/ui/input';
import { Skeleton } from '@/components/ui/skeleton';
import { ROLE_ICONS } from '@/features/projects/access';
import { useDocumentTitle } from '@/lib/use-document-title';

/** Where the token waits while its holder signs in: never in a URL the server could log. */
const PENDING_TOKEN = 'autogenbook.join-token';
const MIN_PASSWORD = 10;

/** The token from `/join#<token>`, else the one kept across a sign-in. The fragment is cleared
 * from the address bar at once, so it stays out of the history and of anything copied. */
function takeToken(): string {
  const fromHash = window.location.hash.replace(/^#/, '');
  if (fromHash) {
    window.sessionStorage.setItem(PENDING_TOKEN, fromHash);
    window.history.replaceState(null, '', window.location.pathname);
    return fromHash;
  }
  return window.sessionStorage.getItem(PENDING_TOKEN) ?? '';
}

function problemCode(error: unknown): string | undefined {
  return error instanceof ApiError ? (error.problem?.code ?? undefined) : undefined;
}

function problemText(error: unknown): string {
  const code = problemCode(error);
  if (code === 'password_too_short') return `At least ${MIN_PASSWORD} characters.`;
  if (code === 'link_invalid') return 'This link no longer works.';
  if (error instanceof ApiError) return error.problem?.detail ?? error.message;
  return 'Something went wrong.';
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
  const lookup = useJoinLookupMutation();
  const started = useRef(false);
  useEffect(() => {
    if (started.current || !token) return;
    started.current = true;
    lookup.mutate(token);
  }, [lookup, token]);

  let body: React.ReactNode;
  if (!token || lookup.isError) {
    body = <Unusable />;
  } else if (!lookup.data) {
    body = (
      <div className="flex flex-col gap-3" aria-busy="true">
        <Skeleton className="h-5 w-2/3" />
        <Skeleton className="h-9 w-full" />
        <Skeleton className="h-9 w-full" />
      </div>
    );
  } else {
    body = <JoinForm token={token} info={lookup.data} />;
  }

  return (
    <div className="flex h-screen items-center justify-center p-8">
      <Card className="w-full max-w-sm">{body}</Card>
    </div>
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

function JoinForm({ token, info }: { token: string; info: JoinInfo }) {
  const navigate = useNavigate();
  const join = useJoinMutation();
  const { data: me, isPending: checkingSession } = useQuery({ ...auth.me(), retry: false });
  const [name, setName] = useState('');
  const [password, setPassword] = useState('');
  const isInvite = info.kind === 'invite';
  const needsAccount = isInvite && !info.accountExists;
  const role = info.role ? ROLE_ICONS[info.role as keyof typeof ROLE_ICONS] : null;

  function finish(projectId: string | null | undefined) {
    window.sessionStorage.removeItem(PENDING_TOKEN);
    void navigate(projectId ? { to: '/p/$projectId', params: { projectId } } : { to: '/' });
  }

  function submit(event: FormEvent) {
    event.preventDefault();
    join.mutate(
      isInvite
        ? needsAccount
          ? { token, displayName: name.trim(), password }
          : { token }
        : { token, password },
      { onSuccess: (joined) => finish(joined.projectId) },
    );
  }

  const error = join.isError ? problemText(join.error) : null;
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
            <Button
              className="w-full"
              onClick={() =>
                me ? void signOut() : void navigate({ to: '/login', search: { redirect: '/join' } })
              }
            >
              {me ? 'Sign out' : 'Sign in'}
            </Button>
          </CardContent>
        </>
      );
    }
  }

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
