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

function list(projectId: string): Member[] {
  const project = db.projects.get(projectId);
  const owner: Member[] = project?.ownerId
    ? [
        {
          userId: project.ownerId,
          email: project.ownerId === MOCK_USER.id ? MOCK_USER.email : 'owner@example.org',
          displayName: project.ownerName ?? 'Owner',
          role: 'owner',
          isActive: true,
          addedAt: null,
        },
      ]
    : [];
  return [...owner, ...(db.members.get(projectId) ?? [])];
}

export const memberHandlers = [
  http.get('*/api/v1/projects/:projectId/members', ({ params }) =>
    HttpResponse.json({ items: list(params.projectId as string) }),
  ),
  http.post('*/api/v1/projects/:projectId/members', async ({ params, request }) => {
    const projectId = params.projectId as string;
    const body = (await request.json()) as MemberCreate;
    const instance = new URL(request.url).pathname;
    const account = MOCK_ACCOUNTS.find((a) => a.email === body.email.trim().toLowerCase());
    if (body.email.trim().toLowerCase() === MOCK_USER.email) {
      return problemResponse(
        422,
        'Validation Failed',
        instance,
        'that account owns the project',
        'already_owner',
      );
    }
    if (!account) {
      return problemResponse(
        404,
        'Not Found',
        instance,
        'there is no active account with that e-mail',
        'user_not_found',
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
    const { role } = (await request.json()) as { role: MemberRole };
    const current = db.members.get(projectId) ?? [];
    const member = current.find((m) => m.userId === params.userId);
    if (!member) {
      return problemResponse(
        404,
        'Not Found',
        new URL(request.url).pathname,
        'not a member',
        'member_not_found',
      );
    }
    member.role = role;
    return HttpResponse.json(member);
  }),
  http.delete('*/api/v1/projects/:projectId/members/:userId', ({ params, request }) => {
    const projectId = params.projectId as string;
    const current = db.members.get(projectId) ?? [];
    if (!current.some((m) => m.userId === params.userId)) {
      return problemResponse(
        404,
        'Not Found',
        new URL(request.url).pathname,
        'not a member',
        'member_not_found',
      );
    }
    db.members.set(
      projectId,
      current.filter((m) => m.userId !== params.userId),
    );
    // The mock user left: the project is no longer theirs to see.
    if (params.userId === MOCK_USER.id) db.projects.delete(projectId);
    return new HttpResponse(null, { status: 204 });
  }),
  http.post('*/api/v1/projects/:projectId/owner', async ({ params, request }) => {
    const projectId = params.projectId as string;
    const { userId } = (await request.json()) as { userId: string };
    const project = db.projects.get(projectId);
    const current = db.members.get(projectId) ?? [];
    const heir = current.find((m) => m.userId === userId);
    if (!project || !heir) {
      return problemResponse(
        404,
        'Not Found',
        new URL(request.url).pathname,
        'not a member',
        'member_not_found',
      );
    }
    const previous = list(projectId)[0];
    const rest = current.filter((m) => m.userId !== userId);
    db.members.set(
      projectId,
      previous ? [...rest, { ...previous, role: 'editor', addedAt: db.now() }] : rest,
    );
    db.projects.set(projectId, { ...project, ownerId: heir.userId, ownerName: heir.displayName });
    return HttpResponse.json({ items: list(projectId) });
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
