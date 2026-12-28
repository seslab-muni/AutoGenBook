import path from 'node:path';
import { expect, test, type Browser, type Locator, type Page } from '@playwright/test';

import { E2E_USER_2_EMAIL, login } from './support/auth';
import { api } from './support/api';

const FIXTURE_PDF = path.join(import.meta.dirname, 'fixtures/sample-source.pdf');
const H = { 'X-Requested-With': 'XMLHttpRequest' };
/** Longer than the card's peek delay (`CITATION_PEEK_DELAY_MS`) and its fade. */
const PAST_THE_DELAY_MS = 600;
/** Everything else that can open over the text: no second surface beside the citation card. */
const OTHER_SURFACES = [
  '[role="dialog"]:not([data-citation-card])',
  '[role="tooltip"]:not([data-citation-card])',
  '[data-slot="hover-card-content"]',
  '[data-slot="dialog-overlay"]',
  '[role="toolbar"][aria-label="Selection actions"]',
].join(', ');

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
    await api(page).get(`/api/v1/projects/${projectId}/outline?limit=50`, { headers: H })
  ).json();
  // A second citation, in a sentence long enough to select a range across it.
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
            contentMarkdown: `${node.contentMarkdown.trimEnd()}\n\nServices are exchanged for services, as a sentence long enough to carry on past a citation [kb_1] and well beyond it says.\n`,
            expectedContentHash: node.contentHash,
          },
        });
        return saved.ok();
      },
      { timeout: 15_000 },
    )
    .toBe(true);
  const member = await api(page).post(`/api/v1/projects/${projectId}/members`, {
    headers: H,
    data: { email: E2E_USER_2_EMAIL, role: 'reader' },
  });
  expect(member.ok()).toBeTruthy();
  return { projectId, nodeId };
}

/** Exactly one surface over the text: the citation card as `card` (or none), nothing else. */
async function expectOnly(on: Page, card: 'peek' | 'pinned' | null): Promise<void> {
  await on.waitForTimeout(PAST_THE_DELAY_MS);
  const cards = on.locator('[data-citation-card]');
  if (card === null) {
    await expect(cards).toHaveCount(0);
  } else {
    await expect(cards).toHaveCount(1);
    await expect(cards).toBeVisible();
    await expect(cards).toHaveAttribute('data-citation-card', card);
    await expect(cards).toHaveAttribute('role', card === 'pinned' ? 'dialog' : 'tooltip');
    // Inside the window, near its edges too.
    const box = (await cards.boundingBox())!;
    const size = on.viewportSize()!;
    expect(box.x).toBeGreaterThanOrEqual(0);
    expect(box.y).toBeGreaterThanOrEqual(0);
    expect(box.x + box.width).toBeLessThanOrEqual(size.width);
    expect(box.y + box.height).toBeLessThanOrEqual(size.height);
  }
  await expect(on.locator(OTHER_SURFACES)).toHaveCount(0);
}

/**
 * The owner's reports: one tap on a citation chip opened its evidence dialog and the chip's hover
 * preview on top of it (iPad, 2026-12-27, #476); one click opened the dialog and the selection
 * toolbar behind it, and hovering showed the dialog's content in a second container (desktop,
 * 2026-12-27, #485). Now a chip has one card: a hovering pointer peeks it, a click or a tap pins
 * the same card (a non-modal dialog, no backdrop, no toolbar); a finger never peeks.
 */
test('a citation has one card: a tap pins it alone; a mouse peeks and pins the same card', async ({
  page,
  browser,
}) => {
  const { projectId, nodeId } = await projectWithCitations(page);
  const section = `/app/p/${projectId}?node=${nodeId}`;

  const tapThrough = async (on: Page, chips: Locator) => {
    await expect(chips.first()).toBeVisible({ timeout: 15_000 });
    await chips.first().tap();
    await expectOnly(on, 'pinned');
    await on.locator('[data-citation-card]').getByRole('button', { name: 'Close' }).tap();
    await expectOnly(on, null);
    // Tapped again, after the card gave the focus back: the same; another chip moves the card.
    // (The later chip first: a card opens below its chip and may cover the next line's chips,
    // depending on how the text wraps at this width; the earlier chip is above it.)
    await chips.nth(1).tap();
    await expectOnly(on, 'pinned');
    await chips.first().tap();
    await expectOnly(on, 'pinned');
    await on.getByRole('heading', { level: 1 }).first().tap();
    await expectOnly(on, null);
  };

  // The owner, in the editable Write view; a reader, in the read-only view (the chips are buttons).
  const owner = await tablet(browser);
  await owner.goto(section);
  await tapThrough(owner, owner.locator('.md-editor [data-cite-signature]'));
  const reader = await tablet(browser, E2E_USER_2_EMAIL);
  await reader.goto(section);
  await tapThrough(reader, reader.locator('button[data-cite-signature]'));

  // A mouse, in the Write view, on a 1000 px window.
  await page.setViewportSize({ width: 1000, height: 740 });
  await page.goto(section);
  const chips = page.locator('.md-editor [data-cite-signature]');
  const chip = chips.nth(1);
  await expect(chip).toBeVisible({ timeout: 15_000 });
  await page.mouse.move(0, 0);
  await chip.hover();
  await expectOnly(page, 'peek');
  await page.mouse.move(0, 0);
  await expectOnly(page, null);
  await chip.hover();
  await expectOnly(page, 'peek');
  const peeked = await page.locator('[data-citation-card]').elementHandle();
  await chip.click();
  await expectOnly(page, 'pinned');
  // The same card, pinned where it peeked, with the focus.
  expect(await peeked!.evaluate((el) => el.getAttribute('data-citation-card'))).toBe('pinned');
  await expect(page.locator('[data-citation-card]')).toBeFocused();
  await chips.first().click();
  await expectOnly(page, 'pinned');
  await page.keyboard.press('Escape');
  await expectOnly(page, null);
  await expect(page.locator('.md-editor')).toBeFocused();

  // A text range across a chip is text a person selected: the toolbar, and no card over it.
  const box = (await chip.boundingBox())!;
  const line = (await chip.evaluate((el) => el.closest('p')!.getBoundingClientRect().left)) + 2;
  await page.mouse.move(line, box.y + box.height / 2);
  await page.mouse.down();
  await page.mouse.move(box.x + box.width + 30, box.y + box.height / 2, { steps: 6 });
  await page.mouse.up();
  await expect(page.getByRole('toolbar', { name: 'Selection actions' })).toBeVisible();
  await chip.hover();
  await page.waitForTimeout(PAST_THE_DELAY_MS);
  await expect(page.locator('[data-citation-card]')).toHaveCount(0);
});
