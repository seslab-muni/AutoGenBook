import AxeBuilder from '@axe-core/playwright';
import { expect, test } from '@playwright/test';

import { login } from './support/auth';
import { settled } from './support/settled';
import { api } from './support/api';

const H = { 'X-Requested-With': 'XMLHttpRequest' };
/** Markdown of every kind the Source view colours (math and a citation stay plain text, as there). */
const MARKUP = [
  '*Emphasis*, **strong**, ~~struck~~, `code`, [a link](https://example.org) and <https://example.org/x>.',
  '> A quotation.',
  '- A list item\n1. A numbered item',
  'Inline math $a^2 + b^2 = c^2$ and a citation [kb_1].',
  '<!-- a comment -->',
  '```\nfenced code\n```',
].join('\n\n');

/**
 * Accessibility smoke (issue #23): `axe-core` over the login screen, the projects hub, the
 * studio, and every dialog reachable from the studio header. Fails on any serious/critical
 * violation - moderate/minor findings are still reported (the full result is logged) but don't
 * fail the run, since axe's heuristics flag some cosmetic-only issues on shadcn/ui's generated
 * primitives that aren't worth gating CI on.
 */
async function expectNoSeriousViolations(
  page: import('@playwright/test').Page,
  label: string,
  { inDialog = false, exclude = [] }: { inDialog?: boolean; exclude?: string[] } = {},
) {
  if (inDialog) {
    // A dialog fades and zooms in: scanned mid-animation, axe blends its content with the dark
    // overlay and reports contrast the open dialog does not have (#414). Scan once it has settled,
    // with every rule on - the contrast exemption that hid real findings in dialogs is gone.
    await settled(page.getByRole('dialog').last());
  }
  const builder = new AxeBuilder({ page });
  for (const selector of exclude) builder.exclude(selector);
  const results = await builder.analyze();
  const serious = results.violations.filter(
    (violation) => violation.impact === 'serious' || violation.impact === 'critical',
  );
  if (serious.length > 0) {
    console.log(`axe violations on ${label}:`, JSON.stringify(serious, null, 2));
  }
  expect(serious, `${label} has serious/critical axe violations`).toEqual([]);
}

// Both themes (the app follows the system's, `next-themes` `defaultTheme="system"`): contrast in dark
// mode is its own set of colours (#414).
for (const colorScheme of ['light', 'dark'] as const) {
  test.describe(`accessibility (${colorScheme})`, () => {
    test.use({ colorScheme });

    test('login screen', async ({ page }) => {
      await page.goto('/app/login');
      await expectNoSeriousViolations(page, 'login');
    });

    test('projects hub', async ({ page }) => {
      await login(page);
      await expectNoSeriousViolations(page, 'projects hub');
    });

    test('projects hub with a finished run', async ({ page }) => {
      // A fresh database has no succeeded run, so the hub's run status colours were never scanned.
      await login(page);
      await page.getByRole('button', { name: 'New Project', exact: true }).click();
      await page.getByLabel('Title', { exact: true }).fill(`E2E A11y run ${Date.now()}`);
      await page.getByLabel('Topic').fill('Checking the run status colours.');
      await page.getByRole('button', { name: 'Create project' }).click();
      await expect(page).toHaveURL(/\/p\/[^/]+$/);
      await expect(page.getByRole('dialog')).toBeHidden();
      const projectId = new URL(page.url()).pathname.split('/').pop()!;
      // The fake CLI reviews a section whose title holds "issues" (one major, one minor issue).
      await page
        .getByRole('textbox', { name: 'Outline', exact: true })
        .fill('1. Only chapter\n  1.1 Known issues\n  1.2 A long section');
      await page.getByRole('button', { name: /^Apply/ }).click();
      await expect(page.getByRole('tree', { name: 'Outline' })).toBeVisible();
      await page.getByRole('button', { name: 'Run', exact: true }).click();
      await page.getByRole('button', { name: 'Start run' }).click();
      await expect(page.getByText('Succeeded', { exact: true }).first()).toBeVisible({
        timeout: 30_000,
      });
      await expectNoSeriousViolations(page, 'run detail with a succeeded run');
      await page.goto('/app/');
      await expect(page.getByText('Succeeded').first()).toBeVisible();
      await expectNoSeriousViolations(page, 'projects hub with a succeeded run');
      // Issue #383: whoever started the run is told that it finished; the open list is scanned too.
      await page.getByRole('button', { name: /^Notifications, \d+ unread$/ }).click();
      const panel = page.getByRole('dialog', { name: 'Notifications' });
      await expect(
        panel.getByRole('button', { name: /^Run finished \(Full run\), unread:/ }).first(),
      ).toBeVisible();
      await expectNoSeriousViolations(page, 'notifications', { inDialog: true });
      await page.keyboard.press('Escape');

      // Issue #385: the outline with open review issues, and its issue filter.
      await page.goto(`/app/p/${projectId}`);
      const issueFilter = page.locator('[data-issue-filter]');
      // Named by what it shows, so speech input can say it (label-content-name-mismatch).
      await expect(issueFilter).toHaveAccessibleName(
        'Show only sections with open review issues: 1 major, 1 minor',
      );
      await expectNoSeriousViolations(page, 'studio with open review issues');
      await issueFilter.click();
      await expect(issueFilter).toHaveAttribute('aria-pressed', 'true');
      await expectNoSeriousViolations(page, 'studio filtered to sections with issues');
      // The section's review cards in the margin, and the dialogs around a project with a run that
      // the studio test (an empty project) cannot show.
      await page.getByRole('treeitem', { name: 'Known issues' }).click();
      // The column is the landmark; its filter shows the section's margin is in it (#414).
      await expect(page.getByLabel('Filter margin cards')).toBeVisible();
      await expectNoSeriousViolations(page, 'section with review cards in the margin');
      const runDialogs: Array<{ label: string; open: () => Promise<void> }> = [
        {
          label: 'Review overview',
          open: () => page.getByRole('button', { name: 'Review overview' }).click(),
        },
        {
          label: 'Run history',
          open: () => page.getByRole('button', { name: 'Run history' }).click(),
        },
        { label: 'Members', open: () => page.getByRole('button', { name: 'Members' }).click() },
        {
          label: 'Section history',
          open: () => page.getByRole('button', { name: 'History', exact: true }).click(),
        },
        {
          label: 'Account settings',
          open: async () => {
            await page.getByRole('button', { name: 'Account menu' }).click();
            await page.getByRole('menuitem', { name: 'Account settings' }).click();
          },
        },
      ];
      for (const dialog of runDialogs) {
        await dialog.open();
        await expect(page.getByRole('dialog')).toBeVisible();
        await expectNoSeriousViolations(page, dialog.label, { inDialog: true });
        await page.keyboard.press('Escape');
        await expect(page.getByRole('dialog')).toBeHidden();
      }

      // ...and the Source view of a section longer than its pane (its scroller must be reachable).
      const outline = await (
        await api(page).get(`/api/v1/projects/${projectId}/outline?limit=50`, { headers: H })
      ).json();
      const long = outline.items.find((n: { title: string }) => n.title === 'A long section');
      const paragraphs = Array.from(
        { length: 80 },
        (_, i) => `Paragraph ${i + 1}: a line long enough to need scrolling in the Source view.`,
      );
      const saved = await api(page).patch(`/api/v1/projects/${projectId}/outline/${long.id}`, {
        headers: H,
        data: {
          // Markup of every kind the Source view colours, for its contrast (#414).
          contentMarkdown: `## A long section\n\n${MARKUP}\n\n${paragraphs.join('\n\n')}\n`,
        },
      });
      expect(saved.ok()).toBeTruthy();
      await page.goto(`/app/p/${projectId}?node=${long.id}`);
      await page.getByRole('radio', { name: 'Source' }).click();
      const scroller = page.locator('.cm-scroller');
      await expect(scroller).toBeVisible();
      // The rule only looks at a region that scrolls: make sure this one does.
      expect(await scroller.evaluate((el) => el.scrollHeight > el.clientHeight)).toBe(true);
      await expectNoSeriousViolations(page, 'Source view of a long section');
    });

    test('chapter summaries, key terms and the glossary', async ({ page }) => {
      // Issue #449: the fake CLI drafts a digest for each chapter a run with the setting writes;
      // issue #484: a new project has the setting on without anyone turning it on.
      await login(page);
      await page.getByRole('button', { name: 'New Project', exact: true }).click();
      await page.getByLabel('Title', { exact: true }).fill(`E2E A11y digests ${Date.now()}`);
      await page.getByLabel('Topic').fill('Checking chapter summaries.');
      await page.getByRole('button', { name: 'Create project' }).click();
      await expect(page).toHaveURL(/\/p\/[^/]+$/);
      await expect(page.getByRole('dialog')).toBeHidden();
      const projectId = new URL(page.url()).pathname.split('/').pop()!;
      const created = await api(page).get(`/api/v1/projects/${projectId}`, { headers: H });
      expect((await created.json()).chapterDigests).toBe(true);
      await page
        .getByRole('textbox', { name: 'Outline', exact: true })
        .fill('1. Foundations\n  1.1 Terms\n  1.2 Models\n2. Practice');
      await page.getByRole('button', { name: /^Apply/ }).click();
      await expect(page.getByRole('tree', { name: 'Outline' })).toBeVisible();
      // No text yet: no digest icon, no glossary.
      await expect(
        page
          .getByRole('tree', { name: 'Outline' })
          .getByRole('button', { name: /Summary and key terms/ }),
      ).toHaveCount(0);
      await expect(page.getByRole('button', { name: 'Glossary', exact: true })).toHaveCount(0);
      await page.getByRole('button', { name: 'Run', exact: true }).click();
      await expect(
        page.getByRole('button', {
          name: 'Chapter summaries and key terms: about 6–10 % more tokens and time',
        }),
      ).toBeVisible();
      await page.getByRole('button', { name: 'Start run' }).click();
      await expect(page.getByText('Succeeded', { exact: true }).first()).toBeVisible({
        timeout: 30_000,
      });
      await page.goto(`/app/p/${projectId}`);
      const badge = page
        .getByRole('tree', { name: 'Outline' })
        .getByRole('button', { name: 'Summary and key terms: drafted by the system' })
        .first();
      await expect(badge).toBeVisible();
      await expectNoSeriousViolations(page, 'outline with chapter summary icons');
      await badge.click();
      await expect(page.getByTestId('digest-view')).toBeVisible();
      await expect(page.getByRole('textbox', { name: 'Summary' })).not.toBeEmpty();
      await expectNoSeriousViolations(page, 'a chapter summary and its key terms');
      await page.getByRole('button', { name: 'History', exact: true }).click();
      await expect(page.getByRole('dialog', { name: 'History' })).toBeVisible();
      await expectNoSeriousViolations(page, 'chapter summary history', { inDialog: true });
      await page.keyboard.press('Escape');
      await expect(page.getByRole('dialog')).toBeHidden();
      await page.getByRole('button', { name: 'Glossary', exact: true }).click();
      await expect(page.getByTestId('glossary-view')).toBeVisible();
      await expectNoSeriousViolations(page, 'glossary');
      // At 1000 px the outline, the glossary and its pointers still fit.
      await page.setViewportSize({ width: 1000, height: 800 });
      await expectNoSeriousViolations(page, 'glossary at 1000 px');
      await page.setViewportSize({ width: 1280, height: 720 });
    });

    test('studio and its dialogs', async ({ page }) => {
      await login(page);

      const projectTitle = `E2E A11y ${Date.now()}`;
      await page.getByRole('button', { name: 'New Project', exact: true }).click();
      await page.getByLabel('Title', { exact: true }).fill(projectTitle);
      await page.getByLabel('Topic').fill('Verifying dialog accessibility.');
      await page.getByRole('button', { name: 'Create project' }).click();
      await expect(page).toHaveURL(/\/p\/[^/]+$/);
      // The New Project dialog (mounted once at the root layout, so it survives this navigation)
      // plays a ~200ms close animation after `closeModal()` - scanning before it fully unmounts
      // would flag its fading-out content's transient near-zero contrast as a false positive.
      await expect(page.getByRole('dialog')).toBeHidden();
      await expectNoSeriousViolations(page, 'studio with the outline composer');

      // The draft an import would make (issue #185), then the outline tree it becomes.
      await page
        .getByRole('textbox', { name: 'Outline', exact: true })
        .fill('1. Accessibility\n  1.1 Keyboard\n2. Contrast');
      await expect(
        page.getByRole('list', { name: 'Draft outline' }).getByText('Keyboard'),
      ).toBeVisible();
      await expectNoSeriousViolations(page, 'studio with an outline draft');
      await page.getByRole('button', { name: /^Apply/ }).click();
      await expect(page.getByRole('tree', { name: 'Outline' })).toBeVisible();

      // A selected section, so axe also sees the editor header, the margin and its empty state (the
      // margin is where comments, review issues and the copilot's suggestions live).
      await page.getByRole('treeitem', { name: 'Keyboard' }).click();
      // The column is the landmark; its filter shows the section's margin is in it (#414).
      await expect(page.getByLabel('Filter margin cards')).toBeVisible();
      await expectNoSeriousViolations(page, 'studio with a section and its margin');
      // ...and the prompt window, the one new surface that opens from the header.
      await page.getByRole('button', { name: 'Copilot', exact: true }).click();
      await expect(page.getByRole('region', { name: 'Prompt the copilot' })).toBeVisible();
      await expectNoSeriousViolations(page, 'studio with the prompt window open');
      await page.keyboard.press('Escape');

      // The formatting toolbar (#487) with its "More" menu open: a narrow window moves controls
      // there (the toolbar itself is in every scan of a section above).
      await page.setViewportSize({ width: 820, height: 800 });
      const moreFormatting = page
        .getByRole('toolbar', { name: 'Formatting' })
        .getByRole('button', { name: 'More formatting' });
      await expect(moreFormatting).toBeVisible();
      await moreFormatting.click();
      await expect(page.getByRole('menu')).toBeVisible();
      await settled(page.getByRole('menu'));
      await expectNoSeriousViolations(page, 'formatting toolbar with its More menu open');
      await page.keyboard.press('Escape');
      await expect(page.getByRole('menu')).toBeHidden();
      await page.setViewportSize({ width: 1280, height: 720 });

      const dialogs: Array<{ label: string; open: () => Promise<void> }> = [
        {
          label: 'Sources dialog',
          open: () => page.getByRole('button', { name: /^Sources(\s+\d+)?$/ }).click(),
        },
        {
          label: 'Export dialog',
          open: () => page.getByRole('button', { name: /Export/ }).click(),
        },
        {
          label: 'Project settings dialog',
          open: () => page.getByRole('button', { name: /Settings/ }).click(),
        },
      ];

      // The header's search field (issue #304): axe on the header with it, and on the box it opens.
      const field = page.getByRole('button', { name: 'Search', exact: true });
      await expect(field).toBeVisible();
      await field.click();
      await expect(page.getByRole('dialog', { name: 'Search' })).toBeVisible();
      await page.keyboard.type('key');
      await expectNoSeriousViolations(page, 'search from the header', { inDialog: true });
      await page.keyboard.press('Escape');
      await expect(page.getByRole('dialog')).toBeHidden();
      // Narrow: the field becomes an icon button with the same name, nothing else is pushed out.
      await page.setViewportSize({ width: 700, height: 800 });
      await expect(field).toBeVisible();
      expect((await field.boundingBox())?.width).toBeLessThan(48);
      await expect(page.getByRole('button', { name: 'Account menu' })).toBeInViewport();
      await page.setViewportSize({ width: 1280, height: 720 });

      // The command palette (issue #288), both modes, from the keyboard.
      await page.keyboard.press('Control+Shift+P');
      await expect(page.getByRole('dialog', { name: 'Commands' })).toBeVisible();
      await expectNoSeriousViolations(page, 'command palette, commands', { inDialog: true });
      await page.keyboard.press('Control+P');
      await expect(page.getByRole('dialog', { name: 'Search' })).toBeVisible();
      await expectNoSeriousViolations(page, 'command palette, search', { inDialog: true });
      await page.keyboard.press('Escape');
      await expect(page.getByRole('dialog')).toBeHidden();

      for (const dialog of dialogs) {
        await dialog.open();
        await expect(page.getByRole('dialog')).toBeVisible();
        await expectNoSeriousViolations(page, dialog.label, { inDialog: true });
        await page.keyboard.press('Escape');
        await expect(page.getByRole('dialog')).toBeHidden();
      }

      // Issue #384: how the text came to be, from the Export dialog's header.
      await page.getByRole('button', { name: /Export/ }).click();
      await page.getByRole('button', { name: 'How the text came to be' }).click();
      await expect(page.getByRole('dialog', { name: 'How the text came to be' })).toBeVisible();
      await expectNoSeriousViolations(page, 'How the text came to be', { inDialog: true });
      await page.keyboard.press('Escape');
      await expect(page.getByRole('dialog')).toBeHidden();

      await page.getByRole('button', { name: 'Run', exact: true }).click();
      await expect(page.getByRole('dialog')).toBeVisible();
      await expectNoSeriousViolations(page, 'Start run dialog', { inDialog: true });
    });
  });
}
