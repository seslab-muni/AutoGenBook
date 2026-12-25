import { http, HttpResponse } from 'msw';

import type { AccessRequest, Account, Invite, MemberCreate } from '@/api/types';
import { admitsEmail } from '@/lib/email-domains';

import { db, type MockLink } from './db';
import { MOCK_USER } from './fixtures';
import { MOCK_ACCOUNTS, accountByEmail, refuse } from './members';
import { problemResponse } from './problem';

/** Issue #348, as the API answers: administrators' accounts, one-time links and invites. */

const HOUR = 3_600_000;

function later(hours: number): string {
  return new Date(Date.now() + hours * HOUR).toISOString();
}

/** The mock API's accounts: the mock user, `MOCK_ACCOUNTS`, and any an administrator created. */
function allAccounts(): Account[] {
  const base = [
    { userId: MOCK_USER.id, email: MOCK_USER.email, displayName: MOCK_USER.displayName },
    ...MOCK_ACCOUNTS,
  ].map((a): Account => ({
    id: a.userId,
    email: a.email,
    displayName: a.displayName,
    isActive: !db.deactivatedAccounts.has(a.userId),
    isAdmin: a.userId === MOCK_USER.id && db.isAdmin,
    hasLlmKey: a.userId === MOCK_USER.id && db.llmKey !== null,
    ownedProjects: [...db.projects.values()].filter((p) => p.ownerId === a.userId).length,
    createdAt: '2026-01-05T09:00:00Z',
  }));
  return [
    ...base,
    ...db.createdAccounts.map((a) => ({ ...a, isActive: !db.deactivatedAccounts.has(a.id) })),
  ].sort((a, b) => a.displayName.localeCompare(b.displayName));
}

function notAdmin(instance: string) {
  return db.isAdmin
    ? null
    : problemResponse(403, 'Forbidden', instance, 'administrators only', 'not_admin');
}

function newToken(): string {
  return `tok-${crypto.randomUUID()}`;
}

function linkInvalid(instance: string) {
  return problemResponse(404, 'Not Found', instance, 'this link no longer works', 'link_invalid');
}

/** Drops every pending link `match` selects (a newer one replaces them). */
function revokeLinks(match: (link: MockLink) => boolean): void {
  for (const [token, link] of db.links) if (match(link)) db.links.delete(token);
}

function passwordLink(userId: string, email: string) {
  revokeLinks((link) => link.kind === 'password' && link.userId === userId);
  const token = newToken();
  db.links.set(token, { kind: 'password', email, userId });
  return { token, expiresAt: later(24) };
}

/** Issue #355: new requests first, then newest first, as the API lists them. */
function requestList() {
  const items = [...db.accessRequests].sort(
    (a, b) =>
      Number(a.status !== 'new') - Number(b.status !== 'new') ||
      b.createdAt.localeCompare(a.createdAt),
  );
  return { items, newCount: items.filter((r) => r.status === 'new').length };
}

function requestNotFound(instance: string) {
  return problemResponse(
    404,
    'Not Found',
    instance,
    'no such access request',
    'access_request_not_found',
  );
}

function decide(request: AccessRequest, status: AccessRequest['status'], userId?: string) {
  Object.assign(request, {
    status,
    decidedAt: db.now(),
    decidedBy: MOCK_USER.id,
    userId: userId ?? null,
  });
  return request;
}

export const accountHandlers = [
  // The public page's form answers the same whatever happens.
  http.post('*/api/v1/access-requests', async ({ request }) => {
    const body = (await request.json()) as { displayName: string; email: string; note?: string };
    const email = body.email.trim().toLowerCase();
    if (
      admitsEmail(email, db.inviteDomains) &&
      !allAccounts().some((a) => a.email === email) &&
      !db.accessRequests.some((r) => r.status === 'new' && r.email === email)
    ) {
      db.accessRequests.push({
        id: db.nextId(),
        email,
        displayName: body.displayName.trim(),
        note: body.note?.trim() || null,
        status: 'new',
        createdAt: db.now(),
      });
    }
    return new HttpResponse(null, { status: 202 });
  }),
  http.get('*/api/v1/admin/access-requests', ({ request }) => {
    return notAdmin(new URL(request.url).pathname) ?? HttpResponse.json(requestList());
  }),
  http.post('*/api/v1/admin/access-requests/:requestId/approve', ({ params, request }) => {
    const instance = new URL(request.url).pathname;
    const refused = notAdmin(instance);
    if (refused) return refused;
    const found = db.accessRequests.find((r) => r.id === params.requestId);
    if (!found) return requestNotFound(instance);
    if (found.status === 'approved') {
      return problemResponse(
        409,
        'Conflict',
        instance,
        'approved already',
        'access_request_decided',
      );
    }
    const existing = allAccounts().find((a) => a.email === found.email);
    if (existing) {
      return HttpResponse.json({
        request: decide(found, 'approved', existing.id),
        account: existing,
        link: null,
        accountExisted: true,
      });
    }
    const account: Account = {
      id: db.nextId(),
      email: found.email,
      displayName: found.displayName,
      isActive: true,
      isAdmin: false,
      hasLlmKey: false,
      ownedProjects: 0,
      createdAt: db.now(),
    };
    db.createdAccounts.push(account);
    return HttpResponse.json({
      request: decide(found, 'approved', account.id),
      account,
      link: passwordLink(account.id, account.email),
      accountExisted: false,
    });
  }),
  http.post('*/api/v1/admin/access-requests/:requestId/dismiss', ({ params, request }) => {
    const instance = new URL(request.url).pathname;
    const refused = notAdmin(instance);
    if (refused) return refused;
    const found = db.accessRequests.find((r) => r.id === params.requestId);
    if (!found) return requestNotFound(instance);
    if (found.status !== 'new') {
      return problemResponse(
        409,
        'Conflict',
        instance,
        'decided already',
        'access_request_decided',
      );
    }
    return HttpResponse.json(decide(found, 'dismissed'));
  }),
  http.delete('*/api/v1/admin/access-requests', ({ request }) => {
    const url = new URL(request.url);
    const refused = notAdmin(url.pathname);
    if (refused) return refused;
    const statuses = url.searchParams.getAll('status');
    const before = db.accessRequests.length;
    db.accessRequests = db.accessRequests.filter(
      (r) => !statuses.includes(r.status) || r.status === 'approved',
    );
    return HttpResponse.json({ deleted: before - db.accessRequests.length });
  }),
  http.delete('*/api/v1/admin/access-requests/:requestId', ({ params, request }) => {
    const instance = new URL(request.url).pathname;
    const refused = notAdmin(instance);
    if (refused) return refused;
    const found = db.accessRequests.find((r) => r.id === params.requestId);
    if (!found) return requestNotFound(instance);
    if (found.status === 'approved') {
      return problemResponse(
        409,
        'Conflict',
        instance,
        'an approved request stays',
        'access_request_approved',
      );
    }
    db.accessRequests = db.accessRequests.filter((r) => r.id !== found.id);
    return new HttpResponse(null, { status: 204 });
  }),
  // Usage (issue #364): the mock user's own rows, a project's, everyone's for administrators.
  http.get('*/api/v1/usage', () =>
    HttpResponse.json({
      since: null,
      until: null,
      rows: db.usageRows.filter((row) => row.userId === MOCK_USER.id),
    }),
  ),
  http.get('*/api/v1/projects/:projectId/usage', ({ params }) =>
    HttpResponse.json({
      since: null,
      until: null,
      rows: db.usageRows.filter((row) => row.projectId === params.projectId),
    }),
  ),
  http.get('*/api/v1/admin/usage', ({ request }) => {
    return (
      notAdmin(new URL(request.url).pathname) ??
      HttpResponse.json({ since: null, until: null, rows: db.usageRows })
    );
  }),
  http.get('*/api/v1/admin/users', ({ request }) => {
    return notAdmin(new URL(request.url).pathname) ?? HttpResponse.json({ items: allAccounts() });
  }),
  http.post('*/api/v1/admin/users', async ({ request }) => {
    const instance = new URL(request.url).pathname;
    const refused = notAdmin(instance);
    if (refused) return refused;
    const body = (await request.json()) as { email: string; displayName: string };
    const email = body.email.trim().toLowerCase();
    if (allAccounts().some((a) => a.email === email)) {
      return problemResponse(
        409,
        'Conflict',
        instance,
        'an account with this e-mail exists',
        'account_exists',
      );
    }
    const account: Account = {
      id: db.nextId(),
      email,
      displayName: body.displayName.trim(),
      isActive: true,
      isAdmin: false,
      hasLlmKey: false,
      ownedProjects: 0,
      createdAt: db.now(),
    };
    db.createdAccounts.push(account);
    return HttpResponse.json({ account, link: passwordLink(account.id, email) }, { status: 201 });
  }),
  http.patch('*/api/v1/admin/users/:userId', async ({ params, request }) => {
    const instance = new URL(request.url).pathname;
    const refused = notAdmin(instance);
    if (refused) return refused;
    const userId = params.userId as string;
    const { isActive } = (await request.json()) as { isActive: boolean };
    const account = allAccounts().find((a) => a.id === userId);
    if (!account)
      return problemResponse(404, 'Not Found', instance, 'no such user', 'user_not_found');
    if (!isActive && userId === MOCK_USER.id) {
      return problemResponse(
        422,
        'Validation Failed',
        instance,
        'you cannot deactivate yourself',
        'cannot_deactivate_self',
      );
    }
    if (isActive) db.deactivatedAccounts.delete(userId);
    else {
      db.deactivatedAccounts.add(userId);
      revokeLinks((link) => link.kind === 'password' && link.userId === userId);
    }
    return HttpResponse.json(allAccounts().find((a) => a.id === userId));
  }),
  http.post('*/api/v1/admin/users/:userId/password-link', ({ params, request }) => {
    const instance = new URL(request.url).pathname;
    const refused = notAdmin(instance);
    if (refused) return refused;
    const account = allAccounts().find((a) => a.id === params.userId);
    if (!account)
      return problemResponse(404, 'Not Found', instance, 'no such user', 'user_not_found');
    if (!account.isActive) {
      return problemResponse(
        422,
        'Validation Failed',
        instance,
        'the account is deactivated',
        'inactive_user',
      );
    }
    return HttpResponse.json(passwordLink(account.id, account.email));
  }),

  http.get('*/api/v1/projects/:projectId/invites', ({ params, request }) => {
    const projectId = params.projectId as string;
    const instance = new URL(request.url).pathname;
    const refused = refuse(projectId, instance, 'share') ?? invitesOff(instance);
    return refused ?? HttpResponse.json({ items: db.invites.get(projectId) ?? [] });
  }),
  http.post('*/api/v1/projects/:projectId/invites', async ({ params, request }) => {
    const projectId = params.projectId as string;
    const instance = new URL(request.url).pathname;
    const refused = refuse(projectId, instance, 'share') ?? invitesOff(instance);
    if (refused) return refused;
    const body = (await request.json()) as MemberCreate;
    const email = body.email.trim().toLowerCase();
    if (!admitsEmail(email, db.inviteDomains)) {
      return problemResponse(
        422,
        'Validation Failed',
        instance,
        'invites are only for addresses at the admitted domains',
        'email_domain_not_allowed',
      );
    }
    if (accountByEmail(email)?.userId === db.projects.get(projectId)?.ownerId) {
      return problemResponse(
        422,
        'Validation Failed',
        instance,
        "that is the owner's own address",
        'already_owner',
      );
    }
    const rest = (db.invites.get(projectId) ?? []).filter((i) => i.email !== email);
    revokeLinks(
      (link) => link.kind === 'invite' && link.projectId === projectId && link.email === email,
    );
    const invite: Invite = {
      id: db.nextId(),
      email,
      role: body.role,
      createdAt: db.now(),
      expiresAt: later(168),
      invitedBy: MOCK_USER.id,
    };
    db.invites.set(projectId, [invite, ...rest]);
    const token = newToken();
    db.links.set(token, { kind: 'invite', email, projectId, inviteId: invite.id, role: body.role });
    return HttpResponse.json({ invite, token }, { status: 201 });
  }),
  http.delete('*/api/v1/projects/:projectId/invites/:inviteId', ({ params, request }) => {
    const projectId = params.projectId as string;
    const instance = new URL(request.url).pathname;
    const refused = refuse(projectId, instance, 'share') ?? invitesOff(instance);
    if (refused) return refused;
    const current = db.invites.get(projectId) ?? [];
    if (!current.some((i) => i.id === params.inviteId)) {
      return problemResponse(404, 'Not Found', instance, 'no such invite', 'invite_not_found');
    }
    db.invites.set(
      projectId,
      current.filter((i) => i.id !== params.inviteId),
    );
    revokeLinks((link) => link.inviteId === params.inviteId);
    return new HttpResponse(null, { status: 204 });
  }),

  http.post('*/api/v1/join/lookup', async ({ request }) => {
    const instance = new URL(request.url).pathname;
    const { token } = (await request.json()) as { token: string };
    const link = usableLink(token);
    if (!link) return linkInvalid(instance);
    return HttpResponse.json({
      kind: link.kind,
      email: link.email,
      accountExists: link.kind === 'password' || accountOf(link.email) !== undefined,
      projectTitle: link.projectId ? (db.projects.get(link.projectId)?.title ?? null) : null,
      role: link.role ?? null,
    });
  }),
  // As `AccountService.set_password` / `accept_invite`. The mock session is always `MOCK_USER`
  // (a test that signs out overrides `/auth/me`), so an invite for any other existing account
  // answers `sign_in_required`.
  http.post('*/api/v1/join', async ({ request }) => {
    const instance = new URL(request.url).pathname;
    const body = (await request.json()) as {
      token: string;
      password?: string;
      displayName?: string;
    };
    const link = usableLink(body.token);
    if (!link) return linkInvalid(instance);
    const refuse422 = (detail: string, code: string) =>
      problemResponse(422, 'Validation Failed', instance, detail, code);
    let account = accountOf(link.email);
    if (link.kind === 'password') {
      if (body.password === undefined)
        return refuse422('a password is needed', 'password_required');
      if (body.password.length < 10)
        return refuse422('at least 10 characters', 'password_too_short');
    } else if (account) {
      if (account.id !== MOCK_USER.id) {
        return problemResponse(
          409,
          'Conflict',
          instance,
          'sign in with the invited account first',
          'sign_in_required',
        );
      }
    } else {
      if (!body.displayName?.trim() || body.password === undefined) {
        return refuse422('a name and a password are needed', 'name_and_password_required');
      }
      if (body.password.length < 10)
        return refuse422('at least 10 characters', 'password_too_short');
      account = {
        id: db.nextId(),
        email: link.email,
        displayName: body.displayName.trim(),
        isActive: true,
        isAdmin: false,
        hasLlmKey: false,
        ownedProjects: 0,
        createdAt: db.now(),
      };
      db.createdAccounts.push(account);
    }
    db.links.delete(body.token);
    if (link.projectId && account) {
      db.invites.set(
        link.projectId,
        (db.invites.get(link.projectId) ?? []).filter((i) => i.id !== link.inviteId),
      );
      const members = db.members.get(link.projectId) ?? [];
      const isOwner = db.projects.get(link.projectId)?.ownerId === account.id;
      if (!isOwner && !members.some((m) => m.userId === account!.id)) {
        db.members.set(link.projectId, [
          ...members,
          {
            userId: account.id,
            email: account.email,
            displayName: account.displayName,
            role: link.role!,
            isActive: true,
            addedAt: db.now(),
          },
        ]);
      }
    }
    return HttpResponse.json({
      user: {
        id: account?.id ?? db.nextId(),
        email: link.email,
        displayName: account?.displayName ?? link.email,
        llmKeyConfigurable: db.llmKeyConfigurable,
        llmKeyPolicy: db.llmKeyPolicy,
        llmKey: null,
        isAdmin: false,
      },
      projectId: link.projectId ?? null,
    });
  }),
];

/** A link that can still be used: not deactivated (its account, or the invited e-mail's). */
function usableLink(token: string): MockLink | undefined {
  const link = db.links.get(token);
  if (!link) return undefined;
  const account = accountOf(link.email);
  if (account && !account.isActive) return undefined;
  if (link.kind === 'invite' && (!db.invitesEnabled || !db.projects.get(link.projectId ?? ''))) {
    return undefined;
  }
  return link;
}

function accountOf(email: string): Account | undefined {
  return allAccounts().find((a) => a.email === email);
}

function invitesOff(instance: string) {
  return db.invitesEnabled
    ? null
    : problemResponse(
        403,
        'Forbidden',
        instance,
        'this deployment does not use invite links',
        'invites_disabled',
      );
}
