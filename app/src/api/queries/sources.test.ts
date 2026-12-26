import { useQuery } from '@tanstack/react-query';
import { describe, expect, it, vi } from 'vitest';

import { db } from '@/mocks/db';
import { server } from '@/mocks/server';
import { renderWithQueryClient, waitFor } from '@/test/query-test-utils';

import { outline } from './outline';
import { projects } from './projects';
import type { Page, Source } from '@/api/types';

import {
  SOURCE_JOBS_POLL_MAX_MS,
  SOURCE_JOBS_POLL_MS,
  SOURCE_JOBS_STALL_MS,
  sources,
  useAddSourceMutation,
  useRemoveSourceMutation,
  useSourceJobsPolling,
} from './sources';

const PROJECT_ID = 'book-consensus-quantum-2026';

describe('sources queries', () => {
  it('lists a project’s attached sources', async () => {
    const { result } = renderWithQueryClient(() => useQuery(sources.list(PROJECT_ID)));

    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(
      result.current.data?.items.some((s) => s.name === 'Lamport_1982_ByzantineGenerals.pdf'),
    ).toBe(true);
  });

  it('adding a source invalidates the project’s source list and detail', async () => {
    const file = db.nextId();
    db.files.set(file, {
      id: file,
      filename: 'extra-notes.md',
      contentType: 'text/markdown',
      sizeBytes: 1024,
      sha256: 'sha',
      kind: 'upload',
      kbEligible: true,
      createdAt: db.now(),
    });

    const { result } = renderWithQueryClient(() => ({
      list: useQuery(sources.list(PROJECT_ID)),
      detail: useQuery(projects.detail(PROJECT_ID)),
      add: useAddSourceMutation(PROJECT_ID),
    }));
    await waitFor(() =>
      expect(result.current.list.isSuccess && result.current.detail.isSuccess).toBe(true),
    );
    const countBefore = result.current.detail.data?.sourcesCount ?? 0;

    result.current.add.mutate({ fileId: file });
    await waitFor(() => expect(result.current.add.isSuccess).toBe(true));

    await waitFor(() =>
      expect(result.current.list.data?.items.some((s) => s.name === 'extra-notes.md')).toBe(true),
    );
    await waitFor(() => expect(result.current.detail.data?.sourcesCount).toBe(countBefore + 1));
  });

  it('removing a source invalidates the source list', async () => {
    const sourceId = [...db.sources.values()].find((s) => s.projectId === PROJECT_ID)!.id;
    const { result } = renderWithQueryClient(() => ({
      list: useQuery(sources.list(PROJECT_ID)),
      remove: useRemoveSourceMutation(PROJECT_ID),
    }));
    await waitFor(() => expect(result.current.list.isSuccess).toBe(true));
    expect(result.current.list.data?.items.some((s) => s.id === sourceId)).toBe(true);

    result.current.remove.mutate(sourceId);
    await waitFor(() => expect(result.current.remove.isSuccess).toBe(true));

    await waitFor(() =>
      expect(result.current.list.data?.items.some((s) => s.id === sourceId)).toBe(false),
    );
  });

  it('removing a source refetches the outline, whose scopes the server pruned (issue #138)', async () => {
    const sourceId = 'file-lamport-1982-source';
    const node = db.outlineNodes.get('ch-1')!;
    db.outlineNodes.set('ch-1', { ...node, sourceScope: 'selected', sourceIds: [sourceId] });
    const { result } = renderWithQueryClient(() => ({
      flat: useQuery(outline.flat(PROJECT_ID)),
      remove: useRemoveSourceMutation(PROJECT_ID),
    }));
    await waitFor(() => expect(result.current.flat.isSuccess).toBe(true));
    expect(result.current.flat.data?.items.find((n) => n.id === 'ch-1')?.sourceScope).toBe(
      'selected',
    );

    result.current.remove.mutate(sourceId);

    await waitFor(() =>
      expect(result.current.flat.data?.items.find((n) => n.id === 'ch-1')).toMatchObject({
        sourceScope: 'inherit',
        sourceIds: [],
      }),
    );
  });

  describe('job polling', () => {
    /** Leaves one of the project's sources with a record lookup the mock worker never picks up
     * (it becomes available only in the far future), and counts the project's list reads. */
    function stuckJobAndReads(): () => number {
      const source = [...db.sources.values()].find((s) => s.projectId === PROJECT_ID)!;
      source.jobs = [
        {
          id: 'stuck-job',
          kind: 'bibliography',
          status: 'queued',
          attempts: 0,
          maxAttempts: 3,
          error: null,
          availableAt: '2999-01-01T00:00:00Z',
          updatedAt: '2026-12-19T00:00:00Z',
        },
      ];
      let reads = 0;
      server.events.on('request:start', ({ request }) => {
        if (request.method === 'GET' && new URL(request.url).pathname.endsWith('/sources')) {
          reads += 1;
        }
      });
      return () => reads;
    }

    it('does not poll from the plain list options (editor, scope picker)', async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      try {
        const reads = stuckJobAndReads();
        const { result } = renderWithQueryClient(() => useQuery(sources.list(PROJECT_ID)));
        await waitFor(() => expect(result.current.isSuccess).toBe(true));
        const afterFirst = reads();
        await vi.advanceTimersByTimeAsync(60_000);
        expect(reads()).toBe(afterFirst);
      } finally {
        server.events.removeAllListeners();
        vi.useRealTimers();
      }
    });

    it('backs off per page: two pages with different jobs do not reset each other', () => {
      vi.useFakeTimers();
      try {
        const page = (jobId: string) =>
          ({
            items: [{ jobs: [{ id: jobId, status: 'queued', updatedAt: '2026-12-01T00:00:00Z' }] }],
            total: 1,
            limit: 200,
            offset: 0,
          }) as unknown as Page<Source>;
        const { result } = renderWithQueryClient(() => useSourceJobsPolling());
        const first = { queryHash: 'first', state: { data: page('job-a') } };
        const second = { queryHash: 'second', state: { data: page('job-b') } };
        expect(result.current(first)).toBe(SOURCE_JOBS_POLL_MS);
        expect(result.current(second)).toBe(SOURCE_JOBS_POLL_MS);
        vi.advanceTimersByTime(SOURCE_JOBS_STALL_MS + 1);
        // Neither page's jobs moved: both stop, although the two were read in turn.
        expect(result.current(first)).toBe(false);
        expect(result.current(second)).toBe(false);
      } finally {
        vi.useRealTimers();
      }
    });

    it('backs off while a job does not move, and stops after the stall cap', async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      try {
        const reads = stuckJobAndReads();
        const { result } = renderWithQueryClient(() => {
          const refetchInterval = useSourceJobsPolling();
          return useQuery({ ...sources.list(PROJECT_ID), refetchInterval });
        });
        await waitFor(() => expect(result.current.isSuccess).toBe(true));

        const start = reads();
        await vi.advanceTimersByTimeAsync(60_000);
        const firstMinute = reads() - start;
        // Every 2 s at first would be 30 reads; the back-off makes it far fewer.
        expect(firstMinute).toBeGreaterThan(3);
        expect(firstMinute).toBeLessThan(15);

        await vi.advanceTimersByTimeAsync(SOURCE_JOBS_STALL_MS);
        const stopped = reads();
        await vi.advanceTimersByTimeAsync(4 * SOURCE_JOBS_POLL_MAX_MS);
        expect(reads()).toBe(stopped);
      } finally {
        server.events.removeAllListeners();
        vi.useRealTimers();
      }
    });
  });
});
