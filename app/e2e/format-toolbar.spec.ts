import { expect, test, type Page } from '@playwright/test';

import { api } from './support/api';
import { login } from './support/auth';

const H = { 'X-Requested-With': 'XMLHttpRequest' };

/** A project with one section holding `markdown`; the studio open on it. */
async function sectionWith(page: Page, markdown: string): Promise<void> {
  await login(page);
  const created = await api(page).post('/api/v1/projects', {
    headers: H,
    data: { title: `E2E Formatting ${Date.now()}`, subtitle: '', authors: ['E2E'], topic: 'x' },
  });
  const projectId = ((await created.json()) as { id: string }).id;
  const node = await api(page).post(`/api/v1/projects/${projectId}/outline`, {
    headers: H,
    data: { title: 'Formatting', targetPages: 1 },
  });
  const nodeId = ((await node.json()) as { id: string }).id;
  const saved = await api(page).patch(`/api/v1/projects/${projectId}/outline/${nodeId}`, {
    headers: H,
    data: { contentMarkdown: markdown },
  });
  expect(saved.ok()).toBeTruthy();
  await page.goto(`/app/p/${projectId}?node=${nodeId}`);
}

const toolbar = (page: Page) => page.getByRole('toolbar', { name: 'Formatting' });
const writeText = (page: Page) => page.getByRole('textbox', { name: 'Section text' });
const sourceText = (page: Page) => page.locator('.cm-content');

/**
 * Issue #487: the formatting toolbar formats by button in the Write view, and the Source view shows
 * the Markdown it wrote; the same buttons write Markdown in the Source view, and the Write view
 * shows the formatting.
 */
test('formats by button in Write and in Source, each view showing what the other wrote', async ({
  page,
}) => {
  await sectionWith(page, 'Some words here.\n\nA second paragraph.\n');
  await expect(writeText(page)).toBeVisible();

  // Write: bold on a selected word, pressed while the caret is in it.
  await writeText(page)
    .getByText('Some words here.')
    .dblclick({ position: { x: 60, y: 8 } });
  const bold = toolbar(page).getByRole('button', { name: 'Bold' });
  await bold.click();
  await expect(bold).toHaveAttribute('aria-pressed', 'true');
  await expect(writeText(page).locator('strong')).toHaveCount(1);
  // ...and a list on the second paragraph.
  await writeText(page).getByText('A second paragraph.').click();
  await toolbar(page).getByRole('button', { name: 'Bullet list' }).click();
  await expect(toolbar(page).getByRole('button', { name: 'Bullet list' })).toHaveAttribute(
    'aria-pressed',
    'true',
  );

  await page.getByRole('radio', { name: 'Source' }).click();
  await expect(sourceText(page)).toContainText(/\*\*\w+\*\*/);
  await expect(sourceText(page)).toContainText('- A second paragraph.');
  await expect(toolbar(page)).toHaveAttribute('data-format-view', 'source');

  // Source: italic around a selected word writes the markers; pressed while inside them.
  await sourceText(page).getByText('A second paragraph.').click();
  await page.keyboard.press('End');
  await page.keyboard.press('ArrowLeft');
  await page.keyboard.press('Control+Shift+ArrowLeft');
  const italic = toolbar(page).getByRole('button', { name: 'Italic' });
  await italic.click();
  await expect(sourceText(page)).toContainText('- A second *paragraph*.');
  await expect(italic).toHaveAttribute('aria-pressed', 'true');
  // The key runs the same command: Ctrl+I takes it off again, Ctrl+I puts it back.
  await page.keyboard.press('Control+I');
  await expect(sourceText(page)).toContainText('- A second paragraph.');
  await page.keyboard.press('Control+I');
  await expect(sourceText(page)).toContainText('- A second *paragraph*.');

  await page.getByRole('radio', { name: 'Write' }).click();
  await expect(writeText(page).locator('li em')).toHaveText('paragraph');
  await expect(writeText(page).locator('strong')).toHaveCount(1);
});

test('a heading only at the levels the section can have; formulas open in Source', async ({
  page,
}) => {
  await sectionWith(page, 'Intro line.\n');
  await writeText(page).getByText('Intro line.').click();
  await toolbar(page).getByRole('button', { name: 'Heading' }).click();
  const menu = page.getByRole('menu');
  // A chapter's heading is the document's second level here: its text's heading 1 is the third,
  // and four levels are left down to the sixth.
  await expect(menu.getByRole('menuitemradio')).toHaveText([
    /^Paragraph/,
    /^Heading 1/,
    /^Heading 2/,
    /^Heading 3/,
    /^Heading 4/,
  ]);
  await menu.getByRole('menuitemradio', { name: /Heading 1/ }).click();
  await expect(writeText(page).locator('h3')).toHaveText('Intro line.');

  // A formula with nothing selected: a placeholder, and the Source view opens on it to type over.
  await writeText(page).locator('h3').click();
  await page.keyboard.press('End');
  await page.keyboard.press('Enter');
  await toolbar(page).getByRole('button', { name: 'Inline formula' }).click();
  await expect(page.getByRole('radio', { name: 'Source', checked: true })).toBeVisible();
  await page.keyboard.type('E = mc^2');
  await expect(sourceText(page)).toContainText('### Intro line.');
  await expect(sourceText(page)).toContainText('$E = mc^2$');
});

test.describe('on a touch screen', () => {
  test.use({ hasTouch: true, isMobile: true, viewport: { width: 768, height: 1024 } });

  test('a tap on a disabled control shows why; what does not fit is under "More"', async ({
    page,
  }) => {
    await sectionWith(page, 'Some words here.\n\n- An item\n');
    await expect(writeText(page)).toBeVisible();
    const more = toolbar(page).getByRole('button', { name: 'More formatting' });
    await expect(more).toBeVisible();
    // Nothing wraps to a second line: the row is one control high.
    const row = await toolbar(page).boundingBox();
    expect(row!.height).toBeLessThanOrEqual(48);
    await more.tap();
    // Nothing to undo yet: the entry says so in place, without a hover.
    await expect(page.getByRole('menu').getByRole('menuitem', { name: /Undo/ })).toContainText(
      'Nothing to undo.',
    );
    await page.keyboard.press('Escape');
    await expect(page.getByRole('menu')).toBeHidden();
    // In a list there is no heading: a tap on the heading control shows why, and opens no menu.
    await writeText(page).getByText('An item').tap();
    const heading = toolbar(page).getByRole('button', { name: 'Heading' });
    await expect(heading).toHaveAttribute('aria-disabled', 'true');
    // (Forced: Playwright waits for an `aria-disabled` control to be enabled; a finger does not.)
    await heading.tap({ force: true });
    await expect(page.getByRole('tooltip', { name: /^Heading/ })).toContainText(
      'not in lists, quotes or code',
    );
    await expect(page.getByRole('menu')).toHaveCount(0);
  });
});
