import { waitFor } from '@testing-library/react';
import { http } from 'msw';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { problemResponse } from '@/mocks/problem';
import { server } from '@/mocks/server';
import { queryClient } from '@/app/query-client';
import { router } from '@/app/router';

import { apiClient, fetchWithRateLimitRetry, RATE_LIMIT_RETRY_DELAYS_MS, unwrap } from './client';
import { authKeys, projectKeys } from './queries/keys';

describe('apiClient 401 response middleware', () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('clears the cached session and redirects to /login on a 401 from an ordinary endpoint', async () => {
    queryClient.setQueryData(authKeys.me(), {
      id: 'u1',
      email: 'a@example.com',
      displayName: 'A',
    });
    const navigateSpy = vi.spyOn(router, 'navigate').mockResolvedValue(undefined);
    server.use(
      http.get('*/api/v1/projects', () =>
        problemResponse(401, 'Not authenticated', '/api/v1/projects'),
      ),
    );

    await expect(unwrap(apiClient.GET('/api/v1/projects', {}))).rejects.toThrow();

    // The 401 handler navigates first and only removes the cached session afterward (a dynamic
    // `import('@/app/router')` plus a `.then()` chain — see client.ts's responseMiddleware for
    // why), so both effects land asynchronously rather than immediately after the rejection.
    await waitFor(() => {
      expect(navigateSpy).toHaveBeenCalledWith(
        expect.objectContaining({
          to: '/login',
          search: expect.objectContaining({ redirect: expect.any(String) }),
        }),
      );
    });
    await waitFor(() => {
      expect(queryClient.getQueryData(authKeys.me())).toBeUndefined();
    });
  });

  it('keeps a fragment out of the redirect, and does not redirect on /join (issue #348)', async () => {
    const navigateSpy = vi.spyOn(router, 'navigate').mockResolvedValue(undefined);
    server.use(
      http.get('*/api/v1/projects', () =>
        problemResponse(401, 'Not authenticated', '/api/v1/projects'),
      ),
    );
    // The address bar has the app's prefix (issue #355); the redirect names the router's path.
    window.history.replaceState(null, '', '/app/p/x?node=1#secret-fragment');
    await expect(unwrap(apiClient.GET('/api/v1/projects', {}))).rejects.toThrow();
    await waitFor(() =>
      expect(navigateSpy).toHaveBeenCalledWith(
        expect.objectContaining({ search: { redirect: '/p/x?node=1' } }),
      ),
    );

    navigateSpy.mockClear();
    window.history.replaceState(null, '', '/app/join');
    await expect(unwrap(apiClient.GET('/api/v1/projects', {}))).rejects.toThrow();
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(navigateSpy).not.toHaveBeenCalled();
    window.history.replaceState(null, '', '/');
  });

  it('does not redirect for a 401 from /auth/login itself (that is a normal invalid-credentials response)', async () => {
    const navigateSpy = vi.spyOn(router, 'navigate').mockResolvedValue(undefined);
    server.use(
      http.post('*/api/v1/auth/login', () =>
        problemResponse(401, 'Invalid email or password', '/api/v1/auth/login'),
      ),
    );

    await expect(
      unwrap(
        apiClient.POST('/api/v1/auth/login', {
          body: { email: 'a@example.com', password: 'wrong' },
        }),
      ),
    ).rejects.toThrow();

    expect(navigateSpy).not.toHaveBeenCalled();
  });

  it('does not redirect for a 401 from auth.me() while already on /login', async () => {
    // `login.tsx`'s own `beforeLoad` calls `ensureQueryData(auth.me())` to check for an existing
    // session, and a 401 there is the normal "not logged in" outcome it already handles inline.
    // Without this guard, that expected 401 would still trip this middleware (it only excludes
    // the login *endpoint*, not the `me` probe) and navigate to `/login` again with a `redirect`
    // built from the current (already `/login`) URL — re-running `beforeLoad`, 401ing again, and
    // redirecting again, each hop nesting the previous URL inside `redirect` forever.
    window.history.pushState({}, '', '/login?redirect=%2Fp%2Fabc');
    const navigateSpy = vi.spyOn(router, 'navigate').mockResolvedValue(undefined);
    server.use(
      http.get('*/api/v1/auth/me', () =>
        problemResponse(401, 'Not authenticated', '/api/v1/auth/me'),
      ),
    );

    await expect(unwrap(apiClient.GET('/api/v1/auth/me', {}))).rejects.toThrow();

    expect(navigateSpy).not.toHaveBeenCalled();
  });
});

describe('rate-limited requests (issue #255)', () => {
  const refused = () =>
    new Response('{"title":"Too many requests"}', {
      status: 429,
      headers: { 'X-Rate-Limited': '1', 'Retry-After': '1' },
    });
  const noJitter = () => 0.5;

  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  it("sends a JSON write again after nginx's 429, once the pause is over", async () => {
    vi.useFakeTimers();
    let calls = 0;
    const bodies: unknown[] = [];
    server.use(
      http.put('*/api/v1/projects/p1', async ({ request }) => {
        calls += 1;
        bodies.push(await request.json());
        return calls < 3 ? refused() : Response.json({ ok: true });
      }),
    );
    const done = fetchWithRateLimitRetry(
      new Request('http://localhost/api/v1/projects/p1', {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ title: 'T' }),
      }),
      noJitter,
    );
    await vi.advanceTimersByTimeAsync(RATE_LIMIT_RETRY_DELAYS_MS[0]);
    expect(calls).toBe(2);
    await vi.advanceTimersByTimeAsync(RATE_LIMIT_RETRY_DELAYS_MS[1]);
    const response = await done;
    expect(response.status).toBe(200);
    expect(calls).toBe(3);
    expect(bodies).toEqual([{ title: 'T' }, { title: 'T' }, { title: 'T' }]);
  });

  it('answers at once when the server asks for a longer pause than every retry (the sign-in zone)', async () => {
    let calls = 0;
    server.use(
      http.post('*/api/v1/auth/login', () => {
        calls += 1;
        return new Response('{"title":"Too many attempts"}', {
          status: 429,
          headers: { 'X-Rate-Limited': '1', 'Retry-After': '60' },
        });
      }),
    );
    const response = await fetchWithRateLimitRetry(
      new Request('http://localhost/api/v1/auth/login', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: '{}',
      }),
      noJitter,
    );
    expect(response.status).toBe(429);
    expect(calls).toBe(1);
  });

  it("gives up after the last pause; the API's own 429 and an upload go straight back", async () => {
    vi.useFakeTimers();
    let calls = 0;
    let lookups = 0;
    let uploads = 0;
    server.use(
      http.get('*/api/v1/projects', () => {
        calls += 1;
        return refused();
      }),
      http.post('*/api/v1/projects/p1/sources/s1/lookup', () => {
        lookups += 1;
        return problemResponse(429, 'Too many lookups; try again in a minute', '/lookup');
      }),
      http.post('*/api/v1/files', () => {
        uploads += 1;
        return refused();
      }),
    );
    const done = fetchWithRateLimitRetry(new Request('http://localhost/api/v1/projects'), noJitter);
    for (const delay of RATE_LIMIT_RETRY_DELAYS_MS) await vi.advanceTimersByTimeAsync(delay);
    expect((await done).status).toBe(429);
    expect(calls).toBe(RATE_LIMIT_RETRY_DELAYS_MS.length + 1);

    const lookup = await fetchWithRateLimitRetry(
      new Request('http://localhost/api/v1/projects/p1/sources/s1/lookup', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: '{}',
      }),
    );
    expect([lookup.status, lookups]).toEqual([429, 1]);

    const upload = await fetchWithRateLimitRetry(
      new Request('http://localhost/api/v1/files', {
        method: 'POST',
        headers: { 'Content-Type': 'application/pdf' },
        body: '%PDF-1.7',
      }),
    );
    expect([upload.status, uploads]).toEqual([429, 1]);
  });

  it('stops waiting when the caller gives up', async () => {
    vi.useFakeTimers();
    let calls = 0;
    server.use(
      http.get('*/api/v1/projects', () => {
        calls += 1;
        return refused();
      }),
    );
    const controller = new AbortController();
    const done = fetchWithRateLimitRetry(
      new Request('http://localhost/api/v1/projects', { signal: controller.signal }),
      noJitter,
    );
    const settled = expect(done).rejects.toBeDefined();
    await vi.advanceTimersByTimeAsync(100);
    controller.abort();
    await settled;
    await vi.advanceTimersByTimeAsync(10_000);
    expect(calls).toBe(1);
  });
});

describe('apiClient access middleware (issue #341)', () => {
  afterEach(() => queryClient.clear());

  it.each([
    [403, 'role_forbidden', 'a project reader cannot do this (edit)'],
    [404, undefined, 'project p1 does not exist'],
  ])(
    'a %s that says the role changed re-reads the projects, not what is in them',
    async (status, code, detail) => {
      queryClient.setQueryData(projectKeys.detail('p1'), { id: 'p1' });
      queryClient.setQueryData(projectKeys.list({ limit: 100 }), { items: [] });
      queryClient.setQueryData(projectKeys.outline('p1'), { items: [] });
      server.use(
        http.patch('*/api/v1/projects/:projectId', () =>
          problemResponse(status, 'Refused', '/api/v1/projects/p1', detail, code),
        ),
      );

      await expect(
        unwrap(
          apiClient.PATCH('/api/v1/projects/{project_id}', {
            params: { path: { project_id: 'p1' } },
            body: { title: 'x' },
          }),
        ),
      ).rejects.toThrow();

      await waitFor(() =>
        expect(queryClient.getQueryState(projectKeys.detail('p1'))?.isInvalidated).toBe(true),
      );
      expect(queryClient.getQueryState(projectKeys.list({ limit: 100 }))?.isInvalidated).toBe(true);
      expect(queryClient.getQueryState(projectKeys.outline('p1'))?.isInvalidated).toBe(false);
    },
  );

  it('leaves the cache alone for any other 404', async () => {
    queryClient.setQueryData(projectKeys.detail('p1'), { id: 'p1' });
    server.use(
      http.get('*/api/v1/runs/:runId', () =>
        problemResponse(404, 'Not Found', '/api/v1/runs/r1', 'run r1 does not exist'),
      ),
    );
    await expect(
      unwrap(apiClient.GET('/api/v1/runs/{run_id}', { params: { path: { run_id: 'r1' } } })),
    ).rejects.toThrow();
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(queryClient.getQueryState(projectKeys.detail('p1'))?.isInvalidated).toBe(false);
  });
});
