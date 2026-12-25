import { readFileSync } from 'node:fs';

import type { Page } from '@playwright/test';
import { expect } from '@playwright/test';

/**
 * Credentials for the account this suite logs in as. Seeded once against the running stack (not
 * by this suite - it has no way to run `api/scripts/users.py` itself) via:
 *
 *   docker compose -f docker-compose.yml -f docker-compose.ci.yml exec -T \
 *     -e AUTOGENBOOK_USER_PASSWORD="$E2E_USER_PASSWORD" api python -m api.scripts.users create \
 *     --email "$E2E_USER_EMAIL" --name "E2E User"
 *
 * and once more with `--email "$E2E_USER_2_EMAIL" --name "E2E Second User"` (same password) for
 * the sharing spec.
 *
 * before `pnpm e2e` runs (see `.github/workflows/ci.yml`'s `e2e` job and `app/README.md`).
 */
export const E2E_USER_EMAIL = process.env.E2E_USER_EMAIL ?? 'e2e@example.com';
export const E2E_USER_PASSWORD = process.env.E2E_USER_PASSWORD ?? 'E2ePassw0rd!';
/** A second account, seeded the same way with the same password (issue #341: sharing). */
export const E2E_USER_2_EMAIL = process.env.E2E_USER_2_EMAIL ?? 'e2e.two@example.com';

/** Where `global-setup.ts` saved the account's session. */
export function sessionFile(email: string): string {
  return `e2e/.auth/${email}.json`;
}

/** Signs the page in as `email`: with the session `global-setup.ts` saved (no sign-in request,
 * so the suite stays under the login rate limit), else through the form. */
export async function login(page: Page, email: string = E2E_USER_EMAIL): Promise<void> {
  try {
    const state = JSON.parse(readFileSync(sessionFile(email), 'utf8')) as {
      cookies: Parameters<ReturnType<Page['context']>['addCookies']>[0];
    };
    await page.context().addCookies(state.cookies);
    await page.goto('/app/');
    await expect(page).toHaveURL('/app/');
    return;
  } catch {
    // No saved session (a single spec run without global setup): sign in through the form.
  }
  await page.goto('/app/login');
  await page.getByLabel('Email').fill(email);
  await page.getByLabel('Password').fill(E2E_USER_PASSWORD);
  await page.getByRole('button', { name: 'Sign in' }).click();
  await expect(page).toHaveURL('/app/');
}
