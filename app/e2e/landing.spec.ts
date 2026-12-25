import AxeBuilder from '@axe-core/playwright';
import { expect, test, type Page } from '@playwright/test';

import { login } from './support/auth';

// Issue #355: the static landing page at `/` - English and Czech, the request form, sign in.

function cspViolations(page: Page): string[] {
  const seen: string[] = [];
  page.on('console', (message) => {
    if (/Content.Security.Policy/i.test(message.text())) seen.push(message.text());
  });
  return seen;
}

test.describe('landing page', () => {
  test('speaks the browser language first, switches and remembers, and signs in', async ({
    browser,
  }) => {
    const context = await browser.newContext({ locale: 'cs-CZ' });
    const page = await context.newPage();
    const violations = cspViolations(page);
    const response = await page.goto('/');
    expect(response?.headers()['content-security-policy']).toContain("default-src 'none'");
    await expect(
      page.getByRole('heading', { level: 1, name: 'Studijní texty psané z vašich zdrojů.' }),
    ).toBeVisible();

    await page.getByRole('link', { name: 'English' }).click();
    await expect(
      page.getByRole('heading', { level: 1, name: 'Course texts written from your sources.' }),
    ).toBeVisible();
    await page.goto('/');
    await expect(page.locator('html')).toHaveAttribute('lang', 'en');

    await page.getByRole('banner').getByRole('link', { name: 'Sign in' }).click();
    await expect(page).toHaveURL(/\/app\/login/);
    expect(violations).toEqual([]);
    await context.close();
  });

  test('takes a signed-in visitor to the app in one step', async ({ page }) => {
    await login(page);
    await page.goto('/');
    await page.getByRole('banner').getByRole('link', { name: 'Sign in' }).click();
    await expect(page).toHaveURL('/app/');
    await expect(page.getByRole('heading', { name: /Studio$/ })).toBeVisible();
  });

  test('sends a request and shows that it was sent', async ({ page }) => {
    const violations = cspViolations(page);
    await page.goto('/?lang=en');
    await page.getByLabel('Name').fill('Jana Nováková');
    await page.getByLabel('University e-mail').fill(`e2e.request.${Date.now()}@example.org`);
    await page.getByLabel(/What would you like to write/).fill('Lecture notes for PA194');
    await page.getByRole('button', { name: 'Request access' }).click();
    await expect(page.getByRole('status')).toContainText(/Thank you\. We will reply by e.mail\./);
    await page.getByRole('button', { name: 'Send another request' }).click();
    await expect(page.getByLabel('Name')).toBeFocused();
    expect(violations).toEqual([]);
  });

  test('reads and switches language with JavaScript off', async ({ browser }) => {
    const context = await browser.newContext({ javaScriptEnabled: false });
    const page = await context.newPage();
    await page.goto('/?lang=cs');
    await expect(page.getByRole('heading', { level: 1 })).toHaveText(
      'Studijní texty psané z vašich zdrojů.',
    );
    await expect(page.getByRole('button', { name: 'Požádat o přístup' })).toBeDisabled();
    await page.getByRole('link', { name: 'English' }).click();
    await expect(page.locator('html')).toHaveAttribute('lang', 'en');
    await context.close();
  });

  test('keeps the trap out of reach of people', async ({ page }) => {
    await page.goto('/?lang=en');
    await expect(page.getByRole('textbox', { name: 'Website' })).toHaveCount(0);
    await page.getByLabel('Name').focus();
    const reached: (string | null)[] = [];
    for (let step = 0; step < 6; step += 1) {
      await page.keyboard.press('Tab');
      reached.push(await page.evaluate(() => document.activeElement?.getAttribute('name') ?? null));
    }
    expect(reached).not.toContain('website');
  });

  for (const colorScheme of ['light', 'dark'] as const) {
    test(`has no serious accessibility findings (${colorScheme})`, async ({ browser }) => {
      const context = await browser.newContext({ colorScheme });
      const page = await context.newPage();
      for (const lang of ['en', 'cs']) {
        await page.goto(`/?lang=${lang}`);
        const results = await new AxeBuilder({ page }).analyze();
        const serious = results.violations.filter(
          (violation) => violation.impact === 'serious' || violation.impact === 'critical',
        );
        expect(serious, `${lang} ${colorScheme}: ${JSON.stringify(serious, null, 2)}`).toEqual([]);
      }
      await context.close();
    });
  }

  // Last: it spends this visitor's budget for the form's route (5 a minute, burst 5).
  test('says "wait a minute" when nginx limits the form, in both languages', async ({ page }) => {
    for (let attempt = 0; attempt < 8; attempt += 1) {
      await page.request.post('/api/v1/access-requests', {
        headers: { 'X-Requested-With': 'XMLHttpRequest' },
        data: { displayName: 'Limit', email: `limit.${attempt}@example.org` },
      });
    }
    for (const [lang, name, email, send, text] of [
      [
        'en',
        'Name',
        'University e-mail',
        'Request access',
        'Too many requests. Wait a minute and try again.',
      ],
      [
        'cs',
        'Jméno',
        'Univerzitní e-mail',
        'Požádat o přístup',
        'Příliš mnoho žádostí. Počkejte minutu a zkuste to znovu.',
      ],
    ] as const) {
      await page.goto(`/?lang=${lang}`);
      await page.getByLabel(name).fill('Jana Nováková');
      await page.getByLabel(email).fill('jana@example.org');
      await page.getByRole('button', { name: send }).click();
      await expect(page.getByRole('alert').filter({ hasText: text })).toBeVisible();
    }
  });
});
