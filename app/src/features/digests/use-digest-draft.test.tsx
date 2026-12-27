import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, renderHook } from '@testing-library/react';
import type { ReactNode } from 'react';
import { describe, expect, it } from 'vitest';

import type { ChapterDigest } from '@/api/types';
import { useDigestDraft } from '@/features/digests/use-digest-draft';

function render(initial: ChapterDigest) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );
  return renderHook(({ d }: { d: ChapterDigest }) => useDigestDraft('p', 'ch-1', d, false), {
    wrapper,
    initialProps: { d: initial },
  });
}

function digest(summary: string, hash: string, at: string): ChapterDigest {
  return {
    nodeId: 'ch-1',
    summary,
    terms: [{ term: 'quorum', definition: 'A majority.', nodeId: null, support: '' }],
    origin: 'system',
    drafted: true,
    stale: false,
    checks: { stats: {} },
    contentHash: hash,
    updatedAt: at,
  };
}

describe('useDigestDraft (issue #449)', () => {
  it('ignores a text older than the one the form is based on', () => {
    const now = digest('Now.', 'h2', '2026-12-27T03:00:00Z');
    const { result, rerender } = render(now);
    // A fetch that started before the last save lands after it with the earlier text.
    rerender({ d: digest('Earlier.', 'h1', '2026-12-27T02:59:00Z') });
    expect(result.current.draft.summary).toBe('Now.');
    expect(result.current.state).toBe('saved');
  });

  it('keeps a half-typed term when another text arrives, as a conflict', () => {
    const first = digest('Now.', 'h1', '2026-12-27T03:00:00Z');
    const { result, rerender } = render(first);
    act(() =>
      result.current.change({
        summary: 'Now.',
        terms: [
          ...result.current.draft.terms,
          { key: 'k2', term: 'liveness', definition: '', nodeId: null },
        ],
      }),
    );
    expect(result.current.state).toBe('incomplete');
    rerender({ d: digest('Someone else.', 'h2', '2026-12-27T03:01:00Z') });
    expect(result.current.state).toBe('conflict');
    expect(result.current.draft.terms.map((t) => t.term)).toEqual(['quorum', 'liveness']);
    // A clean form takes another text, keeping each term's key (nothing remounts).
    act(() => result.current.takeTheirs());
    const keys = result.current.draft.terms.map((t) => t.key);
    rerender({ d: digest('Later.', 'h3', '2026-12-27T03:02:00Z') });
    expect(result.current.draft.summary).toBe('Later.');
    expect(result.current.draft.terms.map((t) => t.key)).toEqual(keys.slice(0, 1));
  });
});
