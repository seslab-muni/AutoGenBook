import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { renderHook } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { projectKeys } from '@/api/queries/keys';
import type { Source } from '@/api/types';

type SourceJob = Source['jobs'][number];

import { useFigureJobsSettled } from './use-figure-jobs-settled';

function source(status: SourceJob['status']): Source {
  return {
    id: 's1',
    jobs: [{ id: 'j1', kind: 'figures', status } as SourceJob],
  } as Source;
}

describe('useFigureJobsSettled', () => {
  it('refetches the figures when a figures job stops running', () => {
    const client = new QueryClient();
    const invalidate = vi.spyOn(client, 'invalidateQueries');
    const { rerender } = renderHook(({ sources }) => useFigureJobsSettled('p1', sources), {
      initialProps: { sources: [source('queued')] },
      wrapper: ({ children }) => (
        <QueryClientProvider client={client}>{children}</QueryClientProvider>
      ),
    });
    rerender({ sources: [source('running')] });
    expect(invalidate).not.toHaveBeenCalled();
    rerender({ sources: [source('succeeded')] });
    expect(invalidate).toHaveBeenCalledWith({ queryKey: projectKeys.figures('p1') });
  });
});
