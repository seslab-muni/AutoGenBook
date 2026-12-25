import { mkdirSync } from 'node:fs';

import { request, type FullConfig } from '@playwright/test';

import { E2E_USER_2_EMAIL, E2E_USER_EMAIL, E2E_USER_PASSWORD, sessionFile } from './support/auth';

/**
 * Signs each e2e account in once for the whole run and saves its session cookie: the login
 * route allows 5 sign-ins a minute per visitor (nginx `login_req`), fewer than the specs would
 * use, and a CI retry would use more. `login()` reuses the saved session.
 */
export default async function globalSetup(config: FullConfig): Promise<void> {
  const baseURL = config.projects[0]?.use.baseURL ?? 'http://127.0.0.1:8080';
  mkdirSync('e2e/.auth', { recursive: true });
  for (const email of [E2E_USER_EMAIL, E2E_USER_2_EMAIL]) {
    const context = await request.newContext({ baseURL });
    const response = await context.post('/api/v1/auth/login', {
      headers: { 'X-Requested-With': 'XMLHttpRequest' },
      data: { email, password: E2E_USER_PASSWORD },
    });
    if (!response.ok()) throw new Error(`could not sign ${email} in: ${response.status()}`);
    await context.storageState({ path: sessionFile(email) });
    await context.dispose();
  }
}
