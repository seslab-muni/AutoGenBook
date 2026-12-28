import path from 'node:path';
import { expect, test, type Browser, type Page } from '@playwright/test';

import { withRateLimitRetry } from './support/api';
import { E2E_USER_2_EMAIL, login } from './support/auth';

const FIXTURE_PDF = path.join(import.meta.dirname, 'fixtures/sample-source.pdf');
const H = { 'X-Requested-With': 'XMLHttpRequest' };
/** Longer than the chip preview's rest delay (`CITATION_POPOVER_DELAY_MS`) and its fade. */
const PAST_THE_DELAY_MS = 600;

/** A tablet held in landscape, as the owner's iPad: a finger, no hover. */
async function tablet(browser: Browser, email?: string): Promise<Page> {
  const context = await browser.newContext({
    hasTouch: true,
    isMobile: true,
    viewport: { width: 1000, height: 740 },
    deviceScaleFactor: 2,
  });
  const page = await context.newPage();
  await login(page, email);
  return page;
}

/** A project with one generated section citing its one source; the second account a reader. */
async function projectWithCitations(page: Page): Promise<{ projectId: string; nodeId: string }> {
  await login(page);
  await page.getByRole('button', { name: 'New Project', exact: true }).click();
  await page.getByLabel('Title', { exact: true }).fill(`E2E Touch ${Date.now()}`);
  await page.getByLabel('Topic').fill('Citations on a touch screen.');
  await page.getByRole('button', { name: 'Create project' }).click();
  await expect(page).toHaveURL(/\/p\/[^/]+$/);
  await expect(page.getByRole('dialog')).toBeHidden();
  const projectId = new URL(page.url()).pathname.split('/').pop()!;
  await page.getByRole('button', { name: /^Sources(\s+\d+)?$/ }).click();
  await page.getByLabel('Upload files').setInputFiles(FIXTURE_PDF);
  await expect(page.getByText('Attached.')).toBeVisible({ timeout: 15_000 });
  await page.keyboard.press('Escape');
  await page.getByRole('textbox', { name: 'Outline', exact: true }).fill('1. Only chapter');
  await page.getByRole('button', { name: /^Apply/ }).click();
  await page.getByRole('button', { name: 'Run', exact: true }).click();
  await page.getByRole('button', { name: 'Start run' }).click();
  await expect(page.getByText('Succeeded', { exact: true }).first()).toBeVisible({
    timeout: 30_000,
  });
  // Right after the run: the app's own refreshes may take the rate limit's burst for a moment.
  const outline = await (
    await withRateLimitRetry(() =>
      page.request.get(`/api/v1/projects/${projectId}/outline?limit=50`, { headers: H }),
    )
  ).json();
  const member = await withRateLimitRetry(() =>
    page.request.post(`/api/v1/projects/${projectId}/members`, {
      headers: H,
      data: { email: E2E_USER_2_EMAIL, role: 'reader' },
    }),
  );
  expect(member.ok()).toBeTruthy();
  return { projectId, nodeId: outline.items[0].id as string };
}

/**
 * The owner's report (iPad, 2026-12-27): one tap on a citation chip opened its evidence dialog
 * AND the chip's hover preview, which then stayed on top of the dialog. A hover preview is for a
 * pointer that can hover: a tap, a click or the keyboard opens the dialog alone, and the dialog
 * opening closes any preview that shows.
 */
test('a tap on a citation opens its evidence alone, in the Write view and read-only', async ({
  page,
  browser,
}) => {
  const { projectId, nodeId } = await projectWithCitations(page);
  const section = `/app/p/${projectId}?node=${nodeId}`;

  const expectOnlyTheDialog = async (on: Page) => {
    await expect(on.getByRole('dialog')).toBeVisible();
    await on.waitForTimeout(PAST_THE_DELAY_MS);
    await expect(on.getByRole('dialog')).toHaveCount(1);
    // In the DOM at all: the open dialog hides the rest from the accessibility tree (`getByRole`).
    await expect(on.locator('[role="tooltip"]')).toHaveCount(0);
  };
  const closeByTap = async (on: Page) => {
    await on.getByRole('dialog').getByRole('button', { name: 'Close' }).tap();
    await expect(on.getByRole('dialog')).toBeHidden();
    await on.waitForTimeout(PAST_THE_DELAY_MS);
    await expect(on.locator('[role="tooltip"]')).toHaveCount(0);
  };

  // The owner, in the editable Write view.
  const owner = await tablet(browser);
  await owner.goto(section);
  const atom = owner.locator('.md-editor [data-cite-signature]').first();
  await expect(atom).toBeVisible({ timeout: 15_000 });
  await atom.tap();
  await expectOnlyTheDialog(owner);
  await closeByTap(owner);
  // Tapped again, after the dialog gave the focus back: the same.
  await atom.tap();
  await expectOnlyTheDialog(owner);
  await closeByTap(owner);

  // A reader, in the read-only view (the chips are buttons).
  const reader = await tablet(browser, E2E_USER_2_EMAIL);
  await reader.goto(section);
  const chip = reader.locator('button[data-cite-signature]').first();
  await expect(chip).toBeVisible({ timeout: 15_000 });
  await chip.tap();
  await expectOnlyTheDialog(reader);
  await closeByTap(reader);
  await chip.tap();
  await expectOnlyTheDialog(reader);
  await closeByTap(reader);

  // A mouse still previews on hover; its click opens the dialog and the preview closes.
  await page.goto(section);
  const hovered = page.locator('.md-editor [data-cite-signature]').first();
  await expect(hovered).toBeVisible({ timeout: 15_000 });
  await hovered.hover();
  await expect(page.getByRole('tooltip')).toBeVisible();
  await hovered.click();
  await expectOnlyTheDialog(page);
});
