import { expect, test, type Browser, type Locator, type Page } from '@playwright/test';

import { api } from './support/api';
import { E2E_USER_2_EMAIL, login } from './support/auth';

const H = { 'X-Requested-With': 'XMLHttpRequest' };
const WORDS =
  'Services are exchanged for services in every market, and a word like operant names the resources that act.';

/** A project with one generated section, a paragraph of known words added; its section's address. */
async function section(page: Page): Promise<string> {
  await login(page);
  const created = await api(page).post('/api/v1/projects', {
    headers: H,
    data: { title: `E2E Toolbar ${Date.now()}`, subtitle: '', authors: ['E2E'], topic: 'toolbar' },
  });
  const projectId = ((await created.json()) as { id: string }).id;
  expect(
    (
      await api(page).post(`/api/v1/projects/${projectId}/outline`, {
        headers: H,
        data: { title: 'Only chapter', targetPages: 1 },
      })
    ).ok(),
  ).toBeTruthy();
  expect(
    (
      await api(page).post(`/api/v1/projects/${projectId}/runs`, {
        headers: H,
        data: { outline: 'project' },
      })
    ).ok(),
  ).toBeTruthy();
  await expect
    .poll(
      async () => {
        const runs = await (
          await api(page).get(`/api/v1/projects/${projectId}/runs?kind=full&limit=1`, {
            headers: H,
          })
        ).json();
        return runs.items[0]?.status ?? 'none';
      },
      { timeout: 60_000 },
    )
    .toBe('succeeded');
  const outline = await (
    await api(page).get(`/api/v1/projects/${projectId}/outline?limit=50`, { headers: H })
  ).json();
  const nodeId = outline.items[0].id as string;
  // Read and written again if something else saved the section in between (a 409 on its hash).
  await expect
    .poll(
      async () => {
        const node = await (
          await api(page).get(`/api/v1/projects/${projectId}/outline/${nodeId}`, { headers: H })
        ).json();
        const saved = await api(page).patch(`/api/v1/projects/${projectId}/outline/${nodeId}`, {
          headers: H,
          data: {
            contentMarkdown: `${node.contentMarkdown.trimEnd()}\n\n${WORDS}\n`,
            expectedContentHash: node.contentHash,
          },
        });
        return saved.ok();
      },
      { timeout: 15_000 },
    )
    .toBe(true);
  return `/app/p/${projectId}?node=${nodeId}`;
}

/** Selects `word` in the editor as the person would (the editor reads the DOM selection). */
async function selectWord(page: Page, word: string): Promise<void> {
  await page.locator('.md-editor').evaluate((editor, target) => {
    const walker = document.createTreeWalker(editor, NodeFilter.SHOW_TEXT);
    for (let node = walker.nextNode(); node; node = walker.nextNode()) {
      const at = node.textContent?.indexOf(target) ?? -1;
      if (at < 0) continue;
      (editor as HTMLElement).focus();
      const range = document.createRange();
      range.setStart(node, at);
      range.setEnd(node, at + target.length);
      const selection = document.getSelection()!;
      selection.removeAllRanges();
      selection.addRange(range);
      return;
    }
    throw new Error(`no ${target} in the text`);
  }, word);
}

/** Double-clicks `word` in `root`, as a person selects one word with a mouse. */
async function doubleClickWord(page: Page, root: string, word: string): Promise<void> {
  const at = await page.locator(root).evaluate((element, target) => {
    const walker = document.createTreeWalker(element, NodeFilter.SHOW_TEXT);
    for (let node = walker.nextNode(); node; node = walker.nextNode()) {
      const index = node.textContent?.indexOf(target) ?? -1;
      if (index < 0) continue;
      const range = document.createRange();
      range.setStart(node, index);
      range.setEnd(node, index + target.length);
      node.parentElement?.scrollIntoView({ block: 'center' });
      const box = range.getBoundingClientRect();
      return { x: box.left + box.width / 2, y: box.top + box.height / 2 };
    }
    throw new Error(`no ${target} in the text`);
  }, word);
  await page.mouse.dblclick(at.x, at.y);
}

/** A press somewhere that is not the text: a click, or a tap. */
async function pressOn(target: Locator, touch: boolean): Promise<void> {
  if (touch) await target.tap({ position: { x: 4, y: 4 } });
  else await target.click({ position: { x: 4, y: 4 } });
}

async function tablet(browser: Browser): Promise<Page> {
  const context = await browser.newContext({
    hasTouch: true,
    isMobile: true,
    viewport: { width: 1000, height: 740 },
    deviceScaleFactor: 2,
  });
  const page = await context.newPage();
  await login(page);
  return page;
}

/**
 * The owner's report (2026-12-28, issue #506): with a word selected, a click outside the document
 * left the selection toolbar open (a click outside the editor does not change its selection). A
 * press outside the text closes it, a new selection brings it back, and what acts on the
 * selection - the formatting row, the toolbar's Prompt… - still does.
 */
test('the selection toolbar closes on a press outside the text; the formatting row and Prompt… still act', async ({
  page,
  browser,
}) => {
  const address = await section(page);
  const bar = page.getByRole('toolbar', { name: 'Selection actions' });

  for (const touch of [false, true]) {
    const on = touch ? await tablet(browser) : page;
    const toolbar = on.getByRole('toolbar', { name: 'Selection actions' });
    await on.goto(address);
    await expect(on.locator('.md-editor')).toContainText('operant', { timeout: 15_000 });
    // Three places outside the text: the editor's status bar, the outline, the sheet's own heading.
    const outside = [
      on.getByText(/characters · /).first(),
      on.getByRole('tree', { name: 'Outline' }),
      on.getByText(/^Section \d+$/).first(),
    ];
    for (const place of outside) {
      if (touch) await selectWord(on, 'operant');
      else await doubleClickWord(on, '.md-editor', 'operant');
      await expect(toolbar).toBeVisible();
      await pressOn(place, touch);
      await expect(toolbar).toBeHidden();
      // Selected again: back.
      await selectWord(on, 'exchanged');
      await expect(toolbar).toBeVisible();
      await selectWord(on, 'market');
    }
    if (touch) await on.context().close();
  }

  // The formatting row acts on the selection: Bold on the selected word bolds it at once.
  await selectWord(page, 'operant');
  await expect(bar).toBeVisible();
  await page
    .getByRole('toolbar', { name: 'Formatting' })
    .getByRole('button', { name: 'Bold' })
    .click();
  await expect(page.locator('.md-editor strong', { hasText: 'operant' })).toBeVisible();
  // ...and the bar stays with the selection.
  await expect(bar).toBeVisible();

  // Prompt…: its field takes the words typed into it, and stays.
  await selectWord(page, 'resources');
  await bar.getByRole('button', { name: /Prompt/ }).click();
  const instruction = page.getByRole('textbox', { name: 'Instruction for the copilot' });
  await expect(instruction).toBeFocused();
  await instruction.pressSequentially('Say it more plainly');
  await expect(instruction).toHaveValue('Say it more plainly');
  await expect(instruction).toBeVisible();

  // A reviewer in the read-only view comments on a selection too: the same rule.
  const projectId = new URL(page.url()).pathname.split('/')[3]!;
  expect(
    (
      await api(page).post(`/api/v1/projects/${projectId}/members`, {
        headers: H,
        data: { email: E2E_USER_2_EMAIL, role: 'reviewer' },
      })
    ).ok(),
  ).toBeTruthy();
  const reviewerContext = await browser.newContext();
  const reviewer = await reviewerContext.newPage();
  await login(reviewer, E2E_USER_2_EMAIL);
  await reviewer.goto(address);
  await expect(reviewer.locator('[data-markdown-root]').first()).toContainText('operant', {
    timeout: 15_000,
  });
  const reviewerBar = reviewer.getByRole('toolbar', { name: 'Selection actions' });
  await doubleClickWord(reviewer, '[data-markdown-root]', 'market');
  await expect(reviewerBar).toBeVisible();
  await reviewer.getByRole('tree', { name: 'Outline' }).click({ position: { x: 4, y: 4 } });
  await expect(reviewerBar).toBeHidden();
  // A drag that begins in the sheet's margin beside the paragraph and runs into its words selects
  // them: the bar comes.
  const paragraph = reviewer.locator('[data-markdown-root] p', { hasText: 'operant' });
  const box = (await paragraph.boundingBox())!;
  await reviewer.mouse.move(box.x - 16, box.y + 6);
  await reviewer.mouse.down();
  await reviewer.mouse.move(box.x + 160, box.y + 6, { steps: 8 });
  await reviewer.mouse.up();
  await expect(reviewerBar).toBeVisible();
  await reviewerContext.close();
});
