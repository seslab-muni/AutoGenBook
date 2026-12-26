import path from 'node:path';
import AxeBuilder from '@axe-core/playwright';
import { expect, test } from '@playwright/test';

import { login } from './support/auth';

const FIXTURE_PDF = path.join(import.meta.dirname, 'fixtures/sample-source.pdf');
const H = { 'X-Requested-With': 'XMLHttpRequest' };

/**
 * Issue #386: an author's citations checked on demand, and the four statuses (issue #387) with axe
 * on the section. The fake CLI's check (`tests/api/fake_cli.py`) judges a paragraph holding
 * "UNSUPPORTED" unsupported, one holding "PARTLY" partly supported, any other supported.
 */
test('check the citations an author added; every status named and accessible', async ({ page }) => {
  await login(page);
  await page.getByRole('button', { name: 'New Project', exact: true }).click();
  await page.getByLabel('Title', { exact: true }).fill(`E2E Citation check ${Date.now()}`);
  await page.getByLabel('Topic').fill('Checking citations on demand.');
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

  // The author adds citations of their own (as the editor saves them).
  const outline = await (
    await page.request.get(`/api/v1/projects/${projectId}/outline?limit=50`, { headers: H })
  ).json();
  const nodeId: string = outline.items[0].id;
  const edit = async (more: string) => {
    const node = await (
      await page.request.get(`/api/v1/projects/${projectId}/outline/${nodeId}`, { headers: H })
    ).json();
    const saved = await page.request.patch(`/api/v1/projects/${projectId}/outline/${nodeId}`, {
      headers: H,
      data: {
        contentMarkdown: `${node.contentMarkdown.trimEnd()}\n\n${more}\n`,
        expectedContentHash: node.contentHash,
      },
    });
    expect(saved.ok()).toBeTruthy();
  };
  await edit('Widgets are UNSUPPORTED blue [kb_1].\n\nGadgets are PARTLY green [kb_1].');
  await page.goto(`/app/p/${projectId}?node=${nodeId}`);
  const chips = page.locator('.md-editor [data-cite-status]');
  await expect(chips).toHaveCount(3, { timeout: 15_000 });
  await expect(chips.nth(1)).toHaveAttribute('data-cite-status', 'unchecked');

  await page.getByRole('button', { name: 'Check citations' }).click();
  // The check run itself, not the button (which may never be seen spinning on a quick check).
  await expect
    .poll(
      async () => {
        const runs = await (
          await page.request.get(`/api/v1/projects/${projectId}/runs?kind=citation_check&limit=1`, {
            headers: H,
          })
        ).json();
        return runs.items[0]?.status ?? 'none';
      },
      { timeout: 30_000 },
    )
    .toBe('succeeded');
  await expect(chips.nth(1)).toHaveAttribute('data-cite-status', 'flagged', { timeout: 15_000 });
  await expect(chips.nth(0)).toHaveAttribute('data-cite-status', 'checked');
  await expect(chips.nth(2)).toHaveAttribute('data-cite-status', 'partial');
  // A citation added after the check is not checked until someone asks again.
  await edit('Added by hand afterwards [kb_1].');
  await page.reload();
  await expect(chips).toHaveCount(4, { timeout: 15_000 });
  await expect(chips.nth(3)).toHaveAttribute('data-cite-status', 'unchecked');

  const names = await page
    .locator('.md-editor [data-md-kind="citation"]')
    .evaluateAll((els) => els.map((e) => e.getAttribute('aria-label') ?? ''));
  expect(names.map((n) => n.split(', ').slice(1).join(', ').split('.')[0])).toEqual([
    'Auto-check passed',
    'Auto-check flagged',
    'Auto-check found partial support',
    'Not auto-checked',
  ]);
  const results = await new AxeBuilder({ page }).include('.md-editor').analyze();
  const serious = results.violations.filter(
    (v) => v.impact === 'serious' || v.impact === 'critical',
  );
  if (serious.length > 0) console.log('axe on the chips:', JSON.stringify(serious, null, 2));
  expect(serious).toEqual([]);

  // Issue #386 (A3b): the review overview counts the book's citations by those statuses, each with
  // its measured reliability, and never says a person verified anything.
  await page.getByRole('button', { name: 'Review overview' }).click();
  const overview = page.getByRole('dialog', { name: 'Review' });
  const card = overview.locator('section', {
    has: page.getByRole('heading', { name: 'Citations' }),
  });
  for (const [key, name] of [
    ['checked', '1 · Auto-check passed: 9 in 10 truly supported on the labelled set'],
    [
      'partial',
      '1 · Auto-check found partial support: 3 in 10 truly supported on the labelled set',
    ],
    ['flagged', '1 · Auto-check flagged: none truly supported on the labelled set'],
    ['unchecked', '1 · Not auto-checked: never judged'],
  ] as const) {
    await expect(card.locator(`[data-citation-stat="${key}"] [aria-label]`)).toHaveAccessibleName(
      name,
    );
  }
  await expect(card).not.toContainText(/verified/i);
  const onOverview = await new AxeBuilder({ page })
    .include('[role="dialog"]')
    .disableRules(['color-contrast'])
    .analyze();
  const seriousOverview = onOverview.violations.filter(
    (v) => v.impact === 'serious' || v.impact === 'critical',
  );
  if (seriousOverview.length > 0) {
    console.log('axe on the overview:', JSON.stringify(seriousOverview, null, 2));
  }
  expect(seriousOverview).toEqual([]);
});
