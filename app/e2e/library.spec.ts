import path from 'node:path';
import AxeBuilder from '@axe-core/playwright';
import { expect, test } from '@playwright/test';

import { login } from './support/auth';
import { api } from './support/api';

const CSRF = { 'X-Requested-With': 'XMLHttpRequest' };
const LIBRARY = path.join(import.meta.dirname, 'fixtures/czech-zotero.bib');
const FIXTURE_PDF = path.join(import.meta.dirname, 'fixtures/sample-source.pdf');

// Issue #375: a Zotero-style BibTeX library imported into a project: an entry no source is goes to
// "no file yet", a file attached to it makes it a source with the entry's record.
test('import a reference library, then attach a file to an entry without one', async ({ page }) => {
  await login(page);
  const created = await api(page).post('/api/v1/projects', {
    headers: CSRF,
    data: { title: `Library e2e ${Date.now()}`, subtitle: '', authors: ['E2E'], topic: 'library' },
  });
  const project = (await created.json()) as { id: string };
  await page.goto(`/app/p/${project.id}`);
  await page.getByRole('button', { name: /^Sources(\s+\d+)?$/ }).click();
  const sources = page.getByRole('dialog', { name: 'Sources' });
  await sources.getByRole('button', { name: 'Import library' }).click();

  const dialog = page.getByRole('dialog', { name: 'Import library' });
  await dialog.getByLabel('Library file').setInputFiles(LIBRARY);
  await expect(dialog.getByText(/7 entries · 1 without a title/)).toBeVisible();
  const report = dialog.getByRole('checkbox', {
    name: 'Import Metodika hodnocení výzkumných organizací',
  });
  await expect(report).toBeChecked();

  const results = await new AxeBuilder({ page }).disableRules(['color-contrast']).analyze();
  const serious = results.violations.filter(
    (v) => v.impact === 'serious' || v.impact === 'critical',
  );
  expect(serious, JSON.stringify(serious, null, 2)).toEqual([]);

  await dialog.getByRole('button', { name: /^Import \d+$/ }).click();
  await expect(dialog).toBeHidden();
  await sources.getByRole('button', { name: /No file yet/ }).click();
  const list = sources.getByRole('list', { name: 'No file yet' });
  await expect(list.getByRole('listitem')).toHaveCount(7);
  await expect(list.getByText('Rada pro výzkum, vývoj a inovace · 2017')).toBeVisible();

  const chooser = page.waitForEvent('filechooser');
  await list
    .getByRole('button', { name: 'Attach a file to Metodika hodnocení výzkumných organizací' })
    .click();
  await (await chooser).setFiles(FIXTURE_PDF);
  await expect(list.getByRole('listitem')).toHaveCount(6);

  const listed = await api(page).get(`/api/v1/projects/${project.id}/sources`);
  const items = (
    (await listed.json()) as { items: { bibStatus: string; bibRecord: { title: string } | null }[] }
  ).items;
  expect(items.map((s) => [s.bibStatus, s.bibRecord?.title])).toEqual([
    ['manual', 'Metodika hodnocení výzkumných organizací'],
  ]);
});
