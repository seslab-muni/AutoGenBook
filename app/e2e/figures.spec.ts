import { readFile } from 'node:fs/promises';
import path from 'node:path';
import AxeBuilder from '@axe-core/playwright';
import { expect, test, type Page } from '@playwright/test';

import { login } from './support/auth';
import { settled } from './support/settled';

/** One page of text with one vector chart under it ("Figure 1: Growth of service employment"). */
const CHARTS_PDF = path.join(import.meta.dirname, 'fixtures/service-charts.pdf');
const H = { 'X-Requested-With': 'XMLHttpRequest' };

async function waitForRun(page: Page, projectId: string, kind: string): Promise<string> {
  let id = '';
  await expect
    .poll(
      async () => {
        const runs = await (
          await page.request.get(`/api/v1/projects/${projectId}/runs?kind=${kind}&limit=1`, {
            headers: H,
          })
        ).json();
        id = runs.items[0]?.id ?? '';
        return runs.items[0]?.status ?? 'none';
      },
      { timeout: 60_000 },
    )
    .toBe('succeeded');
  return id;
}

/**
 * Issue #466: a source attached after the book's last full run, one of its figures placed in a
 * section: an export prints the figure without a new full run (the export stages the source's
 * figures; the fake CLI, like the engine, prints only a figure a staged source has). Then the
 * Figures dialog, holding that figure, under axe in both themes (issue #459).
 */
test('a figure of a source attached after the last run is exported; the Figures dialog is accessible', async ({
  page,
}) => {
  await login(page);
  const created = await page.request.post('/api/v1/projects', {
    headers: H,
    data: {
      title: `E2E Late figure ${Date.now()}`,
      subtitle: '',
      authors: ['E2E'],
      topic: 'figures',
    },
  });
  const projectId = ((await created.json()) as { id: string }).id;
  const node = await page.request.post(`/api/v1/projects/${projectId}/outline`, {
    headers: H,
    data: { title: 'Services in numbers', targetPages: 2 },
  });
  expect(node.ok()).toBeTruthy();
  const started = await page.request.post(`/api/v1/projects/${projectId}/runs`, {
    headers: H,
    data: { outline: 'project' },
  });
  expect(started.ok()).toBeTruthy();
  await waitForRun(page, projectId, 'full');

  // The source comes after the run; its figures are mined at upload.
  const upload = await page.request.post('/api/v1/files', {
    headers: H,
    multipart: {
      file: {
        name: 'service-charts.pdf',
        mimeType: 'application/pdf',
        buffer: await readFile(CHARTS_PDF),
      },
    },
  });
  const fileId = ((await upload.json()) as { id: string }).id;
  const source = await page.request.post(`/api/v1/projects/${projectId}/sources`, {
    headers: H,
    data: { fileId },
  });
  const sourceId = ((await source.json()) as { id: string }).id;
  let figureKey = '';
  await expect
    .poll(
      async () => {
        const figures = (await (
          await page.request.get(`/api/v1/projects/${projectId}/sources/${sourceId}/figures`, {
            headers: H,
          })
        ).json()) as { key: string; excluded: boolean }[];
        figureKey = figures.find((f) => !f.excluded)?.key ?? '';
        return figureKey;
      },
      { timeout: 60_000 },
    )
    .not.toBe('');

  // Placed in the first section as the editor's figure picker places it (the real engine may
  // have divided the chapter into sections).
  const outline = (await (
    await page.request.get(`/api/v1/projects/${projectId}/outline?limit=50`, { headers: H })
  ).json()) as { items: { id: string; parentId: string | null; sectionNumber: string }[] };
  const parents = new Set(outline.items.map((n) => n.parentId));
  const { id: nodeId, sectionNumber } = outline.items.find((n) => !parents.has(n.id))!;
  const current = await (
    await page.request.get(`/api/v1/projects/${projectId}/outline/${nodeId}`, { headers: H })
  ).json();
  const saved = await page.request.patch(`/api/v1/projects/${projectId}/outline/${nodeId}`, {
    headers: H,
    data: {
      contentMarkdown: `${current.contentMarkdown.trimEnd()}\n\nServices grew for seventy years [fig:${figureKey}].\n\n![Growth of service employment](fig:${figureKey})\n`,
      expectedContentHash: current.contentHash,
    },
  });
  expect(saved.ok()).toBeTruthy();

  await page.goto(`/app/p/${projectId}?node=${nodeId}`);
  await page.getByRole('button', { name: /Export/ }).click();
  const exportDialog = page.getByRole('dialog', { name: 'Export' });
  const pdfCard = page.getByTestId('export-card-pdf');
  await pdfCard.getByRole('button', { name: 'Build PDF' }).click();
  await expect(pdfCard.getByRole('link', { name: 'Download' })).toBeVisible({ timeout: 30_000 });
  const exportId = await waitForRun(page, projectId, 'export');
  const artifacts = (await (
    await page.request.get(`/api/v1/runs/${exportId}/artifacts?limit=50`, { headers: H })
  ).json()) as { items: { kind: string; fileId: string }[] };
  const markdown = artifacts.items.find((a) => a.kind === 'markdown');
  expect(markdown, JSON.stringify(artifacts.items)).toBeDefined();
  const printed = await (
    await page.request.get(`/api/v1/files/${markdown!.fileId}/content`, { headers: H })
  ).text();
  expect(printed).toContain(`](figures/${figureKey}.png)`);

  // Issue #480: the dialog names the section whose figure goes out with its caption as the alt
  // text, under axe in both themes; Review opens the Figures dialog on that figure.
  await expect(exportDialog.getByRole('button', { name: 'Figures: 1 unconfirmed' })).toBeVisible();
  const warning = exportDialog.getByTestId('alt-text-warning');
  await expect(warning).toContainText(
    `Alt text not confirmed in section ${sectionNumber} (1 figure). This figure is exported with its caption as the alternative text.`,
  );
  await expect(exportDialog.getByTestId('alt-text-announcement')).toContainText(
    `Alt text not confirmed in section ${sectionNumber}`,
  );
  for (const colorScheme of ['light', 'dark'] as const) {
    await page.emulateMedia({ colorScheme });
    await expect(page.locator('html')).toHaveClass(
      colorScheme === 'dark' ? /\bdark\b/ : /^(?!.*\bdark\b)/,
    );
    await settled(exportDialog);
    const results = await new AxeBuilder({ page }).include('[role="dialog"]').analyze();
    const serious = results.violations.filter(
      (v) => v.impact === 'serious' || v.impact === 'critical',
    );
    if (serious.length > 0)
      console.log(`axe on the export dialog (${colorScheme}):`, JSON.stringify(serious, null, 2));
    expect(serious, `the export dialog with its warning (${colorScheme})`).toEqual([]);
  }
  await page.emulateMedia({ colorScheme: 'light' });
  await warning.getByRole('button', { name: 'Review' }).click();
  // The export dialog closes as the Figures dialog opens: scanned once it (and its fading
  // overlay) is gone, or axe blends the two.
  await expect(exportDialog).toBeHidden();
  const figuresDialog = page.getByRole('dialog');
  await expect(figuresDialog.getByText('Growth of service employment').first()).toBeVisible();
  for (const colorScheme of ['light', 'dark'] as const) {
    await page.emulateMedia({ colorScheme });
    await expect(page.locator('html')).toHaveClass(
      colorScheme === 'dark' ? /\bdark\b/ : /^(?!.*\bdark\b)/,
    );
    await settled(figuresDialog);
    const results = await new AxeBuilder({ page }).include('[role="dialog"]').analyze();
    const serious = results.violations.filter(
      (v) => v.impact === 'serious' || v.impact === 'critical',
    );
    if (serious.length > 0)
      console.log(`axe on the Figures dialog (${colorScheme}):`, JSON.stringify(serious, null, 2));
    expect(serious, `the Figures dialog (${colorScheme})`).toEqual([]);
  }

  // Confirmed, the warning is gone.
  await figuresDialog.getByRole('textbox', { name: 'Text alternative' }).fill('A line chart.');
  await figuresDialog.getByRole('button', { name: 'Confirm', exact: true }).click();
  await expect
    .poll(async () => {
      const placed = (await (
        await page.request.get(`/api/v1/projects/${projectId}/figures/placed`, { headers: H })
      ).json()) as { unconfirmed: number };
      return placed.unconfirmed;
    })
    .toBe(0);
  await figuresDialog.getByRole('button', { name: 'Close' }).click();
  await expect(figuresDialog).toBeHidden();
  await page.getByRole('button', { name: /Export/ }).click();
  await expect(exportDialog.getByRole('button', { name: 'Figures: all confirmed' })).toBeVisible();
  await expect(exportDialog.getByTestId('alt-text-warning')).toHaveCount(0);
});
