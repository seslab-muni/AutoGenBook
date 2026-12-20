import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { renderHook, waitFor } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { describe, expect, it, vi } from 'vitest';

import { projectKeys } from '@/api/queries/keys';
import type { Source } from '@/api/types';
import { server } from '@/mocks/server';
import { useUiStore } from '@/stores/ui-store';

import { useSourceJobsWatch } from './use-source-jobs-watch';

type SourceJob = Source['jobs'][number];

function source(status: SourceJob['status']): Source {
  return { id: 's1', jobs: [{ id: 'j1', kind: 'figures', status } as SourceJob] } as Source;
}

describe('useSourceJobsWatch (close-out item 4d)', () => {
  it('polls the sources while a job runs and refetches the figures when mining ends', async () => {
    let calls = 0;
    server.use(
      http.get('*/api/v1/projects/p1/sources', () => {
        calls += 1;
        const status = calls === 1 ? 'running' : 'succeeded';
        return HttpResponse.json({ items: [source(status)], total: 1, limit: 50, offset: 0 });
      }),
    );
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const invalidate = vi.spyOn(client, 'invalidateQueries');
    renderHook(() => useSourceJobsWatch('p1', 1), {
      wrapper: ({ children }) => (
        <QueryClientProvider client={client}>{children}</QueryClientProvider>
      ),
    });
    await waitFor(
      () => expect(invalidate).toHaveBeenCalledWith({ queryKey: projectKeys.figures('p1') }),
      { timeout: 8000 },
    );
    expect(calls).toBeGreaterThanOrEqual(2);
  }, 15000);

  it('reads the sources once and stops when no job is active', async () => {
    let calls = 0;
    server.use(
      http.get('*/api/v1/projects/p1/sources', () => {
        calls += 1;
        return HttpResponse.json({
          items: [source('succeeded')],
          total: 1,
          limit: 50,
          offset: 0,
        });
      }),
    );
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    renderHook(() => useSourceJobsWatch('p1', 1), {
      wrapper: ({ children }) => (
        <QueryClientProvider client={client}>{children}</QueryClientProvider>
      ),
    });
    await waitFor(() => expect(calls).toBe(1));
    await new Promise((resolve) => setTimeout(resolve, 1500));
    expect(calls).toBe(1);
  });

  it('starts reading once the project gets its first source', async () => {
    const fetch = vi.fn(() =>
      HttpResponse.json({ items: [source('succeeded')], total: 1, limit: 50, offset: 0 }),
    );
    server.use(http.get('*/api/v1/projects/p1/sources', fetch));
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const { rerender } = renderHook(({ count }) => useSourceJobsWatch('p1', count), {
      initialProps: { count: 0 },
      wrapper: ({ children }) => (
        <QueryClientProvider client={client}>{children}</QueryClientProvider>
      ),
    });
    expect(fetch).not.toHaveBeenCalled();
    rerender({ count: 1 });
    await waitFor(() => expect(fetch).toHaveBeenCalledTimes(1));
  });

  it('keeps a failed read to itself', async () => {
    let calls = 0;
    server.use(
      http.get('*/api/v1/projects/p1/sources', () => {
        calls += 1;
        return HttpResponse.json({ title: 'Unavailable', status: 503 }, { status: 503 });
      }),
    );
    const client = new QueryClient({
      defaultOptions: { queries: { retry: false, throwOnError: true } },
    });
    const { rerender } = renderHook(() => useSourceJobsWatch('p1', 1), {
      wrapper: ({ children }) => (
        <QueryClientProvider client={client}>{children}</QueryClientProvider>
      ),
    });
    await waitFor(() => expect(calls).toBe(1));
    await waitFor(() =>
      expect(client.getQueryState([...projectKeys.sources('p1'), {}])?.status).toBe('error'),
    );
    expect(() => rerender()).not.toThrow();
  });

  it('does not fetch the sources of a project without any', () => {
    const client = new QueryClient();
    const fetch = vi.fn();
    server.use(http.get('*/api/v1/projects/p1/sources', fetch));
    renderHook(() => useSourceJobsWatch('p1', 0), {
      wrapper: ({ children }) => (
        <QueryClientProvider client={client}>{children}</QueryClientProvider>
      ),
    });
    expect(fetch).not.toHaveBeenCalled();
  });

  it('leaves the jobs to the Sources dialog while it is open', () => {
    useUiStore.setState({ activeModal: 'sources' });
    const client = new QueryClient();
    const fetch = vi.fn();
    server.use(http.get('*/api/v1/projects/p1/sources', fetch));
    renderHook(() => useSourceJobsWatch('p1', 1), {
      wrapper: ({ children }) => (
        <QueryClientProvider client={client}>{children}</QueryClientProvider>
      ),
    });
    expect(fetch).not.toHaveBeenCalled();
    useUiStore.setState({ activeModal: null });
  });
});
