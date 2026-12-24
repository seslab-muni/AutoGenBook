import path from 'node:path';
import { expect, test } from '@playwright/test';

import { login } from './support/auth';

const FIXTURE_PDF = path.join(import.meta.dirname, 'fixtures/sample-source.pdf');

/**
 * Full-stack smoke test (issue #23): create project -> upload+attach a source -> paste 2
 * chapters into the composer and apply them -> keyboard edits and undo -> start a run -> wait for it to succeed -> a section shows generated content ->
 * build a PDF export -> download it. Runs against the real Docker Compose stack with the CLI
 * subprocess swapped for `tests/api/fake_cli.py` (see `playwright.config.ts`), so every step is
 * deterministic and fast, with no LLM key needed.
 */
test('project lifecycle: create, source, outline, run, export', async ({ page }) => {
  const projectTitle = `E2E Smoke ${Date.now()}`;

  await login(page);

  await page.getByRole('button', { name: 'New Project', exact: true }).click();
  await page.getByLabel('Title', { exact: true }).fill(projectTitle);
  await page.getByLabel('Topic').fill('Verifying the generation pipeline end to end.');
  await page.getByRole('button', { name: 'Create project' }).click();
  await expect(page).toHaveURL(/\/p\/[^/]+$/);
  // The New Project dialog (mounted once at the root layout, so it survives this navigation)
  // plays a ~200ms close animation after `closeModal()`, during which its own embedded
  // `SourcePicker` still has an "Upload files" input in the DOM - opening Sources before that
  // finishes makes `getByLabel('Upload files')` match two inputs instead of one.
  await expect(page.getByRole('dialog')).toBeHidden();

  // --- Source upload + attach ---
  await page.getByRole('button', { name: /^Sources(\s+\d+)?$/ }).click();
  await page.getByLabel('Upload files').setInputFiles(FIXTURE_PDF);
  await expect(page.getByText('Attached.')).toBeVisible({ timeout: 15_000 });
  // The Sources dialog lists attached files as table rows, not headings (#130).
  await expect(
    page.getByRole('dialog', { name: 'Sources' }).getByText('sample-source.pdf', { exact: true }),
  ).toBeVisible();
  await page.keyboard.press('Escape');

  // --- Author 2 chapters: pasted into the composer, previewed as a draft, applied (issue #185) ---
  const chapterTitles = ['Introduction', 'Findings'];
  await page
    .getByRole('textbox', { name: 'Outline', exact: true })
    .fill('1. Introduction\n2. Findings');
  const draft = page.getByRole('list', { name: 'Draft outline' });
  await expect(draft.getByText('Findings')).toBeVisible();
  await page.getByRole('button', { name: /^Apply/ }).click();
  const firstRow = page.getByRole('treeitem', { name: chapterTitles[0] });
  await expect(firstRow).toBeVisible();

  // --- Keyboard: rename with Enter, a new sibling with Enter, then undo it ---
  await firstRow.click();
  await page.keyboard.press('Enter');
  await page.getByRole('textbox', { name: 'Title' }).fill('Introduction and scope');
  await page.keyboard.press('Enter');
  await page.getByRole('textbox', { name: 'Title' }).fill('Interlude');
  await page.keyboard.press('Enter');
  await page.keyboard.press('Escape');
  await expect(page.getByRole('treeitem', { name: 'Interlude' })).toBeVisible();
  // Ctrl+Z in the tree, then the toolbar's Undo (selecting a row opens its section in the editor).
  await page.getByRole('treeitem', { name: 'Interlude' }).focus();
  await page.keyboard.press('Control+z');
  await expect(page.getByRole('treeitem', { name: 'Interlude' })).toHaveCount(0);
  await page.getByRole('button', { name: 'Undo outline edit' }).click();
  await expect(page.getByRole('treeitem', { name: chapterTitles[0] })).toBeVisible();

  // --- A row's hover actions are clickable; Delete (under More) needs no dialog, undoes with Ctrl+Z ---
  const secondRow = page.getByRole('treeitem', { name: chapterTitles[1] });
  await secondRow.hover();
  await secondRow.getByRole('button', { name: 'More' }).click();
  await page.getByRole('menuitem', { name: 'Delete' }).click();
  await expect(secondRow).toHaveCount(0);
  await expect(page.getByRole('alertdialog')).toHaveCount(0);
  await page.getByRole('button', { name: 'Undo outline edit' }).click();
  await expect(page.getByRole('treeitem', { name: chapterTitles[1] })).toBeVisible();

  // --- Chapter options live in the editor header, not a row action ---
  await firstRow.click();
  await page.getByRole('button', { name: 'Chapter options' }).click();
  await expect(page.getByRole('dialog', { name: 'Chapter options' })).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(page.getByRole('dialog', { name: 'Chapter options' })).not.toBeVisible();

  // --- Start a run ---
  await page.getByRole('button', { name: 'Run', exact: true }).click();
  await page.getByRole('button', { name: 'Start run' }).click();
  await expect(page).toHaveURL(/\/p\/[^/]+\/runs\/[^/]+$/);

  // --- Wait for it to succeed ---
  await expect(page.getByText('Succeeded', { exact: true })).toBeVisible({ timeout: 30_000 });

  // --- A section shows generated content ---
  await page.goto(page.url().replace(/\/runs\/.+$/, ''));
  await page.getByRole('treeitem', { name: chapterTitles[0] }).click();
  // A leaf section opens in the editable Write view: the generated text is in its textbox (and the
  // empty-section note, which only the read-only view ever shows, is not on the page at all).
  const writeView = page.getByRole('textbox', { name: 'Section text' });
  await expect(writeView).toBeVisible();
  await expect(writeView).toHaveAttribute('contenteditable', 'true');
  await expect(writeView).toContainText(/Fake generated content/);
  await expect(
    page.getByText(
      'This section is empty. Switch to Source to write it, or start a run to draft it.',
    ),
  ).toHaveCount(0);

  // --- Cite a source while writing: `[@` opens the picker, Enter inserts the chosen source ---
  await writeView.click();
  await page.keyboard.press('End');
  await page.keyboard.type(' [@');
  const picker = page.getByRole('dialog', { name: 'Cite a source' });
  await expect(picker).toBeVisible();
  await page.keyboard.type('sample');
  // The section's sources may still be loading when `[@` opens the picker (it fills when they
  // come): Enter chooses what is listed, so wait for the source as a user would see it.
  await expect(picker.getByRole('option', { name: 'sample-source.pdf' })).toBeVisible();
  await page.keyboard.press('Enter');
  await expect(picker).toHaveCount(0);
  await expect(writeView.locator('[data-cite-signature^="kb_"]').last()).toBeVisible();

  // --- Build a PDF export and download it ---
  await page.getByRole('button', { name: /Export/ }).click();
  const pdfCard = page.getByTestId('export-card-pdf');
  await pdfCard.getByRole('button', { name: 'Build PDF' }).click();
  const downloadLink = pdfCard.getByRole('link', { name: 'Download' });
  await expect(downloadLink).toBeVisible({ timeout: 30_000 });

  // A plain `page.request.get(href)` doesn't carry the httpOnly session cookie the browser's own
  // click does (the API rejects it with 401) - triggering the real navigation and capturing
  // Playwright's `download` event is the meaningful "download it (expect 200)" check here: the
  // event only fires once the browser actually receives the file, not a 401/error response.
  const [download] = await Promise.all([page.waitForEvent('download'), downloadLink.click()]);
  expect(download.suggestedFilename()).toMatch(/\.pdf$/);
  expect(await download.failure()).toBeNull();
});
