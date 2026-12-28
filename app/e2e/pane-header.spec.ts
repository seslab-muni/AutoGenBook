import { expect, test, type Page } from '@playwright/test';

import { api } from './support/api';
import { login } from './support/auth';

const H = { 'X-Requested-With': 'XMLHttpRequest' };

/** Each header row's top, height and whether its content fits it (no overflow). */
async function headerRows(page: Page) {
  return page.evaluate(() =>
    ['outline', 'margin'].map((name) => {
      const el = document.querySelector<HTMLElement>(`[data-pane-header="${name}"]`)!;
      const box = el.getBoundingClientRect();
      const shown = [...el.querySelectorAll<HTMLElement>('button, [role="group"]')].filter(
        (child) => child.offsetParent !== null,
      );
      const inside = shown.every((child) => {
        const b = child.getBoundingClientRect();
        // ...with room above and below for its 3 px focus ring.
        return (
          b.left >= box.left - 0.5 &&
          b.right <= box.right + 0.5 &&
          b.top >= box.top + 3 &&
          b.bottom <= box.bottom - 3
        );
      });
      return { name, top: Math.round(box.top), height: Math.round(box.height), inside };
    }),
  );
}

/**
 * Issue #504: each side pane has one header row - its controls and its close button - level with
 * the editor's, and every control of it inside the row at the panes' minimum widths.
 */
test('side panes: one header row each, level, nothing outside it at the minimum widths', async ({
  page,
}) => {
  await login(page);
  const created = await api(page).post('/api/v1/projects', {
    headers: H,
    data: { title: `E2E Pane header ${Date.now()}`, subtitle: '', authors: ['E2E'], topic: 'x' },
  });
  const projectId = ((await created.json()) as { id: string }).id;
  const node = await api(page).post(`/api/v1/projects/${projectId}/outline`, {
    headers: H,
    data: { title: 'A section', targetPages: 1 },
  });
  const nodeId = ((await node.json()) as { id: string }).id;
  const section = `/app/p/${projectId}?node=${nodeId}`;

  for (const widths of [
    { outlineWidth: 320, marginWidth: 640 },
    { outlineWidth: 240, marginWidth: 300 },
  ]) {
    await page.evaluate((state) => {
      const raw = JSON.parse(localStorage.getItem('autogenbook-ui') ?? '{"state":{}}');
      raw.state = { ...raw.state, ...state, outlineOpen: true, marginOpen: true };
      localStorage.setItem('autogenbook-ui', JSON.stringify(raw));
    }, widths);
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.goto(section);
    await expect(page.getByLabel('Filter margin cards')).toBeVisible();
    const editorTop = Math.round(
      (await page.getByRole('radio', { name: 'Write' }).boundingBox())!.y,
    );
    for (const row of await headerRows(page)) {
      expect(row, `${row.name} at ${JSON.stringify(widths)}`).toMatchObject({
        top: 64,
        height: 44,
        inside: true,
      });
    }
    expect(editorTop).toBeGreaterThan(64);
    expect(editorTop).toBeLessThan(108);
    // The close buttons are the rows' last controls.
    await expect(page.locator('[data-pane-header="margin"] button').last()).toHaveAccessibleName(
      'Close right pane',
    );
    await expect(page.locator('[data-pane-header="outline"] button').last()).toHaveAccessibleName(
      'Hide outline pane',
    );
  }

  // The narrow-screen sheet: one row too, the close button last.
  await page.setViewportSize({ width: 1000, height: 800 });
  await page.goto(section);
  await page.getByRole('button', { name: 'Show right pane' }).click();
  await expect(page.getByLabel('Filter margin cards')).toBeVisible();
  const sheet = (await headerRows(page)).find((row) => row.name === 'margin')!;
  expect(sheet).toMatchObject({ top: 64, height: 44, inside: true });
  await expect(page.locator('[data-pane-header="margin"] button').last()).toHaveAccessibleName(
    'Close right pane',
  );
});
