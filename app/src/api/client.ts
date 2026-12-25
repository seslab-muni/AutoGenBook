import createClient, { type Middleware } from 'openapi-fetch';

import { authKeys, projectKeys } from '@/api/queries/keys';
import { queryClient } from '@/app/query-client';
import { getAuthHeaders } from '@/auth/session';
import { routerPath } from '@/lib/app-path';

import type { paths } from './schema.gen';
import type { Problem } from './types';

/**
 * Paths in `schema.gen.ts` already carry the full `/api/v1/...` prefix (see
 * `docs/openapi.yaml`'s `servers: [{ url: / }]`), so the base URL is just a
 * host prefix in front of that — the current origin by default, which
 * resolves through the Vite dev proxy or nginx's `/api/` block exactly like
 * a plain relative fetch would in a browser. Spelled out explicitly (rather
 * than left relative) because Node's `fetch` — unlike a browser's — has no
 * document to resolve a relative URL against, which matters for tests.
 */
export const apiBaseUrl = import.meta.env.VITE_API_BASE_URL ?? window.location.origin;

export class ApiError extends Error {
  readonly status: number;
  readonly problem: Problem | undefined;
  readonly url: string;

  constructor(params: {
    status: number;
    problem: Problem | undefined;
    url: string;
    cause?: unknown;
  }) {
    super(
      params.problem?.title ??
        `Request to ${params.url || '<unknown>'} failed with status ${params.status}`,
      {
        cause: params.cause,
      },
    );
    this.name = 'ApiError';
    this.status = params.status;
    this.problem = params.problem;
    this.url = params.url;
  }
}

function isProblem(value: unknown): value is Problem {
  return (
    typeof value === 'object' &&
    value !== null &&
    'status' in value &&
    'title' in value &&
    'type' in value &&
    'instance' in value
  );
}

/** A random id (a UUID where the browser offers one: not over plain HTTP on another host). */
export function createRequestId(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID();
  }
  if (typeof crypto !== 'undefined' && typeof crypto.getRandomValues === 'function') {
    return Array.from(crypto.getRandomValues(new Uint32Array(4)), (word: number) =>
      word.toString(36),
    ).join('');
  }
  return Math.random().toString(36).slice(2);
}

const requestMiddleware: Middleware = {
  onRequest({ request }) {
    const authHeaders = getAuthHeaders();
    for (const [name, value] of Object.entries(authHeaders)) {
      request.headers.set(name, value);
    }
    request.headers.set('X-Request-Id', createRequestId());
    return request;
  },
};

/**
 * A 401 on any request other than `/auth/login` itself means the session died (expired, or
 * signed out in another tab) — not a normal "wrong password" (that 401 is login's own, handled
 * inline by the login form). Clears the cached `auth.me()` and sends the user back to `/login`
 * with the page they were on so a fresh sign-in returns them there.
 *
 * Also skipped while already on `/login`: that route's own `beforeLoad` calls
 * `ensureQueryData(auth.me())` to check for an existing session, and a 401 there is the normal,
 * expected "not logged in" outcome (handled inline by `login.tsx`'s own catch) — not a session
 * that "died". Without this guard, that expected 401 still reaches this middleware (it only
 * excludes the login *endpoint*, not the `me` probe), which would navigate to `/login` again
 * with a `redirect` search param built from the current URL. Since the current URL is already
 * `/login?redirect=...`, that re-navigation re-runs `beforeLoad`, which fetches `auth.me()` again
 * (an errored query always refetches, `staleTime` doesn't protect it), 401s again, and redirects
 * again — each hop percent-encoding the previous one inside `redirect`, growing the URL
 * exponentially forever.
 *
 * `router` is imported dynamically here rather than statically: `@/app/router` eagerly builds
 * the router off the singleton `queryClient` at its own module-load time
 * (`createAppRouter(queryClient)`), and a static import of it from this module would put it in
 * the same circular chain as `@/app/query-client` (which imports `ApiError` from this file) —
 * depending on bundler evaluation order, that can make `router.tsx` run before
 * `@/app/query-client` finishes initializing, permanently baking `undefined` into the router's
 * context. A dynamic import resolves after the initial module graph has settled, so it always
 * sees the fully-initialized singleton.
 */
/** A project's own detail (not its outline, comments, ... under it) or a project list. */
function isProjectOrList(query: { queryKey: readonly unknown[] }): boolean {
  const [root, kind] = query.queryKey;
  if (root !== projectKeys.all[0]) return false;
  return kind === 'list' || (kind === 'detail' && query.queryKey.length === 3);
}

/** Pages a visitor uses without a session: a 401 there is expected, not a session that died. */
const SESSIONLESS_PAGES = new Set(['/login', '/join']);

const responseMiddleware: Middleware = {
  onResponse({ response, schemaPath }) {
    if (
      response.status === 401 &&
      schemaPath !== '/api/v1/auth/login' &&
      // `/join` (issue #348) is used without a session: its own probe of `auth.me()` 401s.
      !SESSIONLESS_PAGES.has(routerPath())
    ) {
      // Never the fragment: it can hold a one-time link's token, which must not reach a URL
      // the server could log (`/login?redirect=...`).
      const current = `${routerPath()}${window.location.search}`;
      // Navigate first, remove the cached query after: `AppHeader`'s `useQuery(auth.me())` is
      // still a mounted, active observer at this point (we're on a protected route), and
      // `removeQueries` on a query with an active observer triggers an immediate refetch to
      // satisfy it — which would 401 again, re-entering this handler in a tight loop that never
      // needs a navigation to break it. Navigating away first unmounts that observer, so the
      // removal afterward has nothing left to refetch.
      void import('@/app/router')
        .then(({ router }) => router.navigate({ to: '/login', search: { redirect: current } }))
        .then(() => queryClient.removeQueries({ queryKey: authKeys.all }));
    }
    if (response.status === 403 || response.status === 404) {
      // Issue #341: a member's role may have changed since the project was loaded - made a
      // reader (403 `role_forbidden`) or removed (404 "project … does not exist"). The failing
      // call shows its own error; the projects' `myRole`/`can` and the lists are read again, so
      // the controls follow what the server now allows (a removed member gets the not-found view).
      void response
        .clone()
        .json()
        .then((body: { code?: string; detail?: string }) => {
          if (
            body?.code === 'role_forbidden' ||
            /^project \S+ does not exist$/.test(body?.detail ?? '')
          ) {
            void queryClient.invalidateQueries({ predicate: isProjectOrList });
          }
        })
        .catch(() => undefined);
    }
    return response;
  },
};

/** Waits before the retries of a rate-limited request (issue #255): about 1 s, 2 s, 4 s. */
export const RATE_LIMIT_RETRY_DELAYS_MS = [1_000, 2_000, 4_000] as const;

/** nginx's own 429 (`@rate_limited` in `app/nginx.conf.template`), not one the API answered. */
function rateLimited(response: Response): boolean {
  return response.status === 429 && response.headers.get('X-Rate-Limited') === '1';
}

/** The longer of the server's `Retry-After` and `backoff`, spread by a quarter either way
 * (`jitter`, 0-1) so a burst refused together does not come back together. */
/** The server's `Retry-After` in milliseconds (0 when absent or unreadable). */
function retryAfterMs(response: Response): number {
  const seconds = Number(response.headers.get('Retry-After'));
  return Number.isFinite(seconds) && seconds > 0 ? seconds * 1_000 : 0;
}

function pauseMs(response: Response, backoff: number, jitter: number): number {
  const asked = Math.min(retryAfterMs(response), 30_000);
  return Math.max(asked, backoff) * (0.75 + jitter / 2);
}

function sleep(ms: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal.aborted) {
      reject(signal.reason);
      return;
    }
    const timer = setTimeout(() => {
      signal.removeEventListener('abort', onAbort);
      resolve();
    }, ms);
    function onAbort() {
      clearTimeout(timer);
      reject(signal.reason);
    }
    signal.addEventListener('abort', onAbort, { once: true });
  });
}

/**
 * `fetch` that sends a request again when nginx's rate limit refused it (`rateLimited`), after the
 * server's `Retry-After` or the next of `RATE_LIMIT_RETRY_DELAYS_MS` (the longer), unless the caller gave up
 * meanwhile (its `signal`). A refused request never reached the API, so sending it again is safe
 * for writes too; only bodiless and JSON requests are kept for that. A 429 from the API itself
 * (too many look-ups, revisions) is a refusal and goes straight to the caller.
 */
export async function fetchWithRateLimitRetry(
  input: Request,
  random: () => number = Math.random,
): Promise<Response> {
  const bodiless = input.method === 'GET' || input.method === 'HEAD';
  const retryable = bodiless || (input.headers.get('Content-Type') ?? '').includes('json');
  for (let attempt = 0; ; attempt += 1) {
    const delay = RATE_LIMIT_RETRY_DELAYS_MS[attempt];
    const request = retryable && delay !== undefined ? input.clone() : input;
    const response = await globalThis.fetch(request);
    if (!rateLimited(response) || !retryable || delay === undefined) return response;
    // A pause longer than every retry together (the sign-in zone's minute): say so at once.
    if (retryAfterMs(response) > RATE_LIMIT_RETRY_DELAYS_MS.at(-1)!) return response;
    await sleep(pauseMs(response, delay, random()), input.signal);
  }
}

export const apiClient = createClient<paths>({
  baseUrl: apiBaseUrl,
  // Never answer an API request from the browser's HTTP cache. API responses are per-user,
  // per-moment JSON; what the browser may have stored under an API URL - a response that
  // happened to carry freshness headers, a cached redirect, an error page a proxy served while
  // the backend was rolling over - is at best stale and at worst not JSON at all. That last
  // case is what every prod deploy used to leave behind: a tab whose `GET /projects/{id}` and
  // outline requests were satisfied from cache with an HTML body (`SyntaxError: Unexpected
  // token '<'`, surfaced here as an `ApiError` with status 0) until the user hard-reloaded.
  // The API sends `Cache-Control: no-store` as well (`api/core/cache_headers.py`); this is the
  // client-side half, which also bypasses anything cached before that header existed.
  cache: 'no-store',
  // openapi-fetch resolves its default `fetch` once, at client-construction time — this wraps
  // it so every call reads `globalThis.fetch` fresh, which MSW (patched in via `server.listen()`
  // after this module has already been imported) needs to be able to intercept requests.
  fetch: fetchWithRateLimitRetry,
});
apiClient.use(requestMiddleware);
apiClient.use(responseMiddleware);

export interface FetchResult<T> {
  data?: T;
  error?: unknown;
  response: Response;
}

/**
 * Awaits an openapi-fetch call and either returns its `data` or throws an
 * `ApiError` — the single place non-2xx responses and network failures
 * become rejections that TanStack Query (and everything else) can rely on.
 */
export async function unwrap<T>(promise: Promise<FetchResult<T>>): Promise<T> {
  let result: FetchResult<T>;
  try {
    result = await promise;
  } catch (cause) {
    throw new ApiError({ status: 0, problem: undefined, url: '', cause });
  }
  if (result.error !== undefined) {
    throw new ApiError({
      status: result.response.status,
      problem: isProblem(result.error) ? result.error : undefined,
      url: result.response.url,
    });
  }
  return result.data as T;
}
