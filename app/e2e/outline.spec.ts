import { expect, test } from '@playwright/test';

import { login } from './support/auth';

/**
 * Outline proposals end to end (issue #185), against the Compose stack's fake CLI
 * (`tests/api/fake_cli.py --plan-only`): a topic-only project proposes an outline, it is applied,
 * and one chapter's sections are proposed and applied.
 */
test('propose an outline, apply it, then propose one chapter’s sections', async ({ page }) => {
  await login(page);
  await page.getByRole('button', { name: 'New Project', exact: true }).click();
  await page.getByLabel('Title', { exact: true }).fill(`E2E Proposal ${Date.now()}`);
  await page.getByLabel('Topic').fill('Statistics for social scientists.');
  await page.getByRole('button', { name: 'Create project' }).click();
  await expect(page.getByRole('dialog')).toBeHidden();

  await page.getByRole('button', { name: 'Propose an outline' }).click();
  const draft = page.getByRole('list', { name: 'Draft outline' });
  await expect(draft.getByText('Methods: part 2')).toBeVisible({ timeout: 60_000 });
  const apply = page.getByRole('button', { name: /^Apply/ });
  await expect(apply).toBeEnabled({ timeout: 30_000 });
  await apply.click();
  const methods = page.getByRole('treeitem', { name: /Methods/ }).first();
  await expect(methods).toBeVisible();

  await methods.hover();
  await methods.getByRole('button', { name: 'More' }).click();
  await page.getByRole('menuitem', { name: 'Propose sections' }).click();
  await expect(apply).toBeEnabled({ timeout: 60_000 });
  await apply.click();
  await expect(page.getByRole('tree', { name: 'Outline' })).toBeVisible();
  await expect(page.getByRole('treeitem', { name: /Methods: part 1/ }).first()).toBeVisible();
});
