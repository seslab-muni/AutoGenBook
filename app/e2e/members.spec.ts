import { expect, test } from '@playwright/test';

import { E2E_USER_2_EMAIL, login } from './support/auth';
import { api } from './support/api';

const CSRF = { 'X-Requested-With': 'XMLHttpRequest' };

// Issue #341: a project is private; the owner shares it, the member sees it as shared and as
// their role allows, and loses it when removed. Issue #348: sharing goes through an invite link,
// which the existing account opens from its own session.
test('owner invites an existing account as reader, then removes them', async ({
  page,
  browser,
}) => {
  await login(page);
  const created = await api(page).post('/api/v1/projects', {
    headers: CSRF,
    data: { title: `Shared e2e ${Date.now()}`, subtitle: '', authors: ['E2E'], topic: 'sharing' },
  });
  expect(created.ok()).toBe(true);
  const project = (await created.json()) as { id: string; title: string };

  await page.goto(`/app/p/${project.id}`);
  await page.getByRole('button', { name: 'Members' }).click();
  const dialog = page.getByRole('dialog', { name: 'Members' });
  await dialog.getByRole('textbox', { name: 'E-mail' }).fill(E2E_USER_2_EMAIL);
  await dialog.getByRole('button', { name: 'Make an invite link' }).click();
  const link = await dialog
    .getByRole('textbox', { name: `Invite link for ${E2E_USER_2_EMAIL}` })
    .inputValue();
  expect(link).toMatch(/\/app\/join#[\w-]{20,}$/);
  const people = dialog.getByRole('list', { name: 'People in this project' });
  await expect(people.getByRole('img', { name: 'Invited, not joined yet' })).toHaveCount(1);

  const other = await browser.newContext();
  const member = await other.newPage();
  await login(member, E2E_USER_2_EMAIL);
  // Issue #355: a link handed out before the app moved under /app (`/join#<token>`) still works:
  // the server redirects the path and the browser keeps the fragment, which it never sends.
  await member.goto(link.replace('/app/join#', '/join#'));
  await expect(member).toHaveURL(/\/app\/join$/); // the token left the address bar
  await member.getByRole('button', { name: 'Join' }).click();
  await expect(member.getByRole('img', { name: 'Your role: Reader' })).toBeVisible();
  await expect(member.getByRole('button', { name: /^Run$/ })).toHaveCount(0);
  await expect(member.getByRole('button', { name: /Settings/ })).toHaveCount(0);
  await member.goto('/app/');
  const shared = member.getByRole('region', { name: 'Shared with me' });
  await expect(shared.getByRole('heading', { name: project.title })).toBeVisible();

  await page.reload();
  // Issue #383: the owner learns that the invite was accepted.
  await page.getByRole('button', { name: /^Notifications, \d+ unread$/ }).click();
  const notifications = page.getByRole('dialog', { name: 'Notifications' });
  await expect(
    notifications.getByRole('button', {
      name: new RegExp(`^Invite accepted, unread: ${project.title} Reader `),
    }),
  ).toBeVisible();
  await page.keyboard.press('Escape');
  await page.getByRole('button', { name: 'Members' }).click();
  await expect(people.getByRole('listitem')).toHaveCount(2);
  await expect(people.getByRole('img', { name: 'Invited, not joined yet' })).toHaveCount(0);
  await dialog.getByRole('button', { name: /^Remove / }).click();
  await page.getByRole('button', { name: 'Remove', exact: true }).click();
  await expect(people.getByRole('listitem')).toHaveCount(1);

  await member.goto(`/app/p/${project.id}`);
  await expect(member.getByText("This project doesn't exist or was removed.")).toBeVisible();
  // Issue #383: they learn that they were removed, and nothing else about the project.
  await member.goto('/app/');
  await member.getByRole('button', { name: /^Notifications, \d+ unread$/ }).click();
  const theirs = member
    .getByRole('dialog', { name: 'Notifications' })
    .getByRole('listitem')
    .filter({ hasText: project.title });
  await expect(theirs).toHaveCount(1);
  await expect(theirs).toContainText('Removed from the project');
  await other.close();
});
