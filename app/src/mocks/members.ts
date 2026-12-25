import { http, HttpResponse } from 'msw';

import type { Member, MemberCreate, MemberRole } from '@/api/types';

import { db } from './db';
import { MOCK_USER } from './fixtures';
import { problemResponse } from './problem';

/** Accounts the mock API knows besides `MOCK_USER` (issue #341): sharing with any other e-mail
 * answers `user_not_found`, as the API does for an address with no active account. */
export const MOCK_ACCOUNTS: readonly Pick<Member, 'userId' | 'email' | 'displayName'>[] = [
  { userId: 'user-mock-2', email: 'grace.hopper@example.org', displayName: 'Grace Hopper' },
  { userId: 'user-mock-3', email: 'alan.turing@example.org', displayName: 'Alan Turing' },
  {
    userId: 'user-mock-4',
    email: 'katherine.johnson@example.org',
    displayName: 'Katherine Johnson',
  },
];

type Account = Pick<Member, 'userId' | 'email' | 'displayName'>;

const ME: Account = {
  userId: MOCK_USER.id,
  email: MOCK_USER.email,
  displayName: MOCK_USER.displayName,
};

function accountById(userId: string): Account | undefined {
  return userId === ME.userId ? ME : MOCK_ACCOUNTS.find((a) => a.userId === userId);
}

export function accountByEmail(email: string): Account | undefined {
  const address = email.trim().toLowerCase();
  return address === ME.email ? ME : MOCK_ACCOUNTS.find((a) => a.email === address);
}

function list(projectId: string): Member[] {
  const project = db.projects.get(projectId);
  if (!project) return [];
  const ownerRow: Member = {
    userId: project.ownerId,
    email: accountById(project.ownerId)?.email ?? 'owner@example.org',
    displayName: project.ownerName,
    role: 'owner',
    isActive: true,
    addedAt: null,
  };
  return [ownerRow, ...(db.members.get(projectId) ?? [])];
}

/** As the API answers: 404 for a project the mock user cannot see, 403 `role_forbidden` for a
 * capability their role lacks. */
export function refuse(projectId: string, instance: string, capability?: 'share' | 'transfer') {
  const project = db.projects.get(projectId);
  if (!project) {
    return problemResponse(404, 'Not Found', instance, `project ${projectId} does not exist`);
  }
  if (capability && !project.can[capability]) {
    return problemResponse(
      403,
      'Forbidden',
      instance,
      `a project ${project.myRole ?? 'outsider'} cannot do this (${capability})`,
      'role_forbidden',
    );
  }
  return null;
}

function memberNotFound(instance: string) {
  return problemResponse(404, 'Not Found', instance, 'not a member', 'member_not_found');
}

export const memberHandlers = [
  http.get('*/api/v1/projects/:projectId/members', ({ params, request }) => {
    const projectId = params.projectId as string;
    return (
      refuse(projectId, new URL(request.url).pathname) ??
      HttpResponse.json({
        items: list(projectId),
        invitesEnabled: db.invitesEnabled,
        inviteDomains: db.inviteDomains,
      })
    );
  }),
  http.post('*/api/v1/projects/:projectId/members', async ({ params, request }) => {
    const projectId = params.projectId as string;
    const instance = new URL(request.url).pathname;
    const refused = refuse(projectId, instance, 'share');
    if (refused) return refused;
    const body = (await request.json()) as MemberCreate;
    const account = accountByEmail(body.email);
    if (!account) {
      return problemResponse(
        404,
        'Not Found',
        instance,
        'there is no active account with that e-mail',
        'user_not_found',
      );
    }
    if (account.userId === db.projects.get(projectId)?.ownerId) {
      return problemResponse(
        422,
        'Validation Failed',
        instance,
        'that account owns the project',
        'already_owner',
      );
    }
    const current = db.members.get(projectId) ?? [];
    if (current.some((m) => m.userId === account.userId)) {
      return problemResponse(
        409,
        'Conflict',
        instance,
        'that account is already a member',
        'already_member',
      );
    }
    const member: Member = { ...account, role: body.role, isActive: true, addedAt: db.now() };
    db.members.set(projectId, [...current, member]);
    return HttpResponse.json(member, { status: 201 });
  }),
  http.patch('*/api/v1/projects/:projectId/members/:userId', async ({ params, request }) => {
    const projectId = params.projectId as string;
    const instance = new URL(request.url).pathname;
    const refused = refuse(projectId, instance, 'share');
    if (refused) return refused;
    const { role } = (await request.json()) as { role: MemberRole };
    const member = (db.members.get(projectId) ?? []).find((m) => m.userId === params.userId);
    if (!member) return memberNotFound(instance);
    member.role = role;
    return HttpResponse.json(member);
  }),
  http.delete('*/api/v1/projects/:projectId/members/:userId', ({ params, request }) => {
    const projectId = params.projectId as string;
    const userId = params.userId as string;
    const instance = new URL(request.url).pathname;
    const refused = refuse(projectId, instance, userId === ME.userId ? undefined : 'share');
    if (refused) return refused;
    if (userId === db.projects.get(projectId)?.ownerId) {
      return problemResponse(
        409,
        'Conflict',
        instance,
        'the owner cannot leave; transfer the project first',
        'owner_cannot_leave',
      );
    }
    const current = db.members.get(projectId) ?? [];
    if (!current.some((m) => m.userId === userId)) return memberNotFound(instance);
    db.members.set(
      projectId,
      current.filter((m) => m.userId !== userId),
    );
    // The mock user left: the project is no longer theirs to see.
    if (userId === ME.userId) db.projects.delete(projectId);
    return new HttpResponse(null, { status: 204 });
  }),
  http.post('*/api/v1/projects/:projectId/owner', async ({ params, request }) => {
    const projectId = params.projectId as string;
    const instance = new URL(request.url).pathname;
    const refused = refuse(projectId, instance, 'transfer');
    if (refused) return refused;
    const { userId } = (await request.json()) as { userId: string };
    const project = db.projects.get(projectId)!;
    const current = db.members.get(projectId) ?? [];
    const heir = current.find((m) => m.userId === userId);
    if (!heir) return memberNotFound(instance);
    const previous = list(projectId)[0];
    const rest = current.filter((m) => m.userId !== userId);
    db.members.set(
      projectId,
      previous ? [...rest, { ...previous, role: 'editor', addedAt: db.now() }] : rest,
    );
    db.projects.set(projectId, { ...project, ownerId: heir.userId, ownerName: heir.displayName });
    // The mock user handed their own project over: they are an editor of it now.
    if (previous?.userId === ME.userId) db.setRole(projectId, 'editor');
    return HttpResponse.json({
      items: list(projectId),
      invitesEnabled: db.invitesEnabled,
      inviteDomains: db.inviteDomains,
    });
  }),
];

/** Makes `MOCK_ACCOUNTS[0]` the owner of a seeded project and the mock user a member with
 * `role` (hub and members-dialog tests). */
export function shareWithMockUser(projectId: string, role: MemberRole): void {
  const project = db.projects.get(projectId);
  const owner = MOCK_ACCOUNTS[0];
  if (!project || !owner) return;
  db.projects.set(projectId, { ...project, ownerId: owner.userId, ownerName: owner.displayName });
  db.setRole(projectId, role);
  db.members.set(projectId, [
    {
      userId: MOCK_USER.id,
      email: MOCK_USER.email,
      displayName: MOCK_USER.displayName,
      role,
      isActive: true,
      addedAt: db.now(),
    },
  ]);
}
