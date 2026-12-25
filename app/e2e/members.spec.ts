import { expect, test } from '@playwright/test';

import { E2E_USER_2_EMAIL, login } from './support/auth';

const CSRF = { 'X-Requested-With': 'XMLHttpRequest' };

// Issue #341: a project is private; the owner shares it, the member sees it as shared and as
// their role allows, and loses it when removed.
test('owner shares a project with a reader, then removes them', async ({ page, browser }) => {
  await login(page);
  const created = await page.request.post('/api/v1/projects', {
    headers: CSRF,
    data: { title: `Shared e2e ${Date.now()}`, subtitle: '', authors: ['E2E'], topic: 'sharing' },
  });
  expect(created.ok()).toBe(true);
  const project = (await created.json()) as { id: string; title: string };

  await page.goto(`/p/${project.id}`);
  await page.getByRole('button', { name: 'Members' }).click();
  const dialog = page.getByRole('dialog', { name: 'Members' });
  await dialog.getByRole('textbox', { name: 'E-mail' }).fill(E2E_USER_2_EMAIL);
  await dialog.getByRole('button', { name: 'Add member' }).click();
  const people = dialog.getByRole('list', { name: 'People in this project' });
  await expect(people.getByRole('listitem')).toHaveCount(2);

  const other = await browser.newContext();
  const member = await other.newPage();
  await login(member, E2E_USER_2_EMAIL);
  const shared = member.getByRole('region', { name: 'Shared with me' });
  await expect(shared.getByRole('heading', { name: project.title })).toBeVisible();
  await shared.getByRole('button', { name: `Open ${project.title}` }).click();
  await expect(member.getByRole('img', { name: 'Your role: Reader' })).toBeVisible();
  await expect(member.getByRole('button', { name: /^Run$/ })).toHaveCount(0);
  await expect(member.getByRole('button', { name: /Settings/ })).toHaveCount(0);

  await dialog.getByRole('button', { name: /^Remove / }).click();
  await page.getByRole('button', { name: 'Remove', exact: true }).click();
  await expect(people.getByRole('listitem')).toHaveCount(1);

  await member.reload();
  await expect(member.getByText("This project doesn't exist or was removed.")).toBeVisible();
  await other.close();
});
