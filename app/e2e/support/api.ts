import type { APIRequestContext, APIResponse, Page } from '@playwright/test';

/**
 * A request of the suite's own (`page.request`), sent again when nginx's rate limit refused it, as
 * the app's client does (`fetchWithRateLimitRetry`, `src/api/client.ts`): only nginx's marked 429,
 * after its `Retry-After` or about 1, 2, 4 s. The app's refreshes at a run's end can take the whole
 * burst of the limit (10 r/s, burst 60 per address, `nginx.conf.template`) for a moment, and a
 * request refused there never reached the API (issue #493).
 */
export async function withRateLimitRetry(send: () => Promise<APIResponse>): Promise<APIResponse> {
  for (const backoff of [1_000, 2_000, 4_000]) {
    const response = await send();
    if (response.status() !== 429 || response.headers()['x-rate-limited'] !== '1') return response;
    const asked = Number(response.headers()['retry-after']) * 1_000 || 0;
    await new Promise((resolve) => setTimeout(resolve, Math.max(asked, backoff)));
  }
  return send();
}

type Options<M extends 'get' | 'post' | 'patch' | 'put' | 'delete'> = Parameters<
  APIRequestContext[M]
>[1];

/** `page.request`, each call through `withRateLimitRetry`: the suite's own API calls. */
export function api(page: Page) {
  const request = page.request;
  return {
    get: (url: string, options?: Options<'get'>) =>
      withRateLimitRetry(() => request.get(url, options)),
    post: (url: string, options?: Options<'post'>) =>
      withRateLimitRetry(() => request.post(url, options)),
    patch: (url: string, options?: Options<'patch'>) =>
      withRateLimitRetry(() => request.patch(url, options)),
    put: (url: string, options?: Options<'put'>) =>
      withRateLimitRetry(() => request.put(url, options)),
    delete: (url: string, options?: Options<'delete'>) =>
      withRateLimitRetry(() => request.delete(url, options)),
  };
}
