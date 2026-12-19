import { describe, expect, it } from 'vitest';

import { settledProposal, useOutlineDraftStore } from './outline-draft-store';

describe('settled outline proposals (issue #239)', () => {
  it('records a proposal once it is replaced or reset, never while it is only read again', () => {
    const store = useOutlineDraftStore.getState();
    store.patch('p1', { proposal: { runId: 'r1', status: 'running' } });
    store.patch('p1', { proposal: { runId: 'r1', status: 'succeeded' } });
    expect(settledProposal('p1')).toBeNull();

    store.patch('p1', { proposal: { runId: 'r2', status: 'queued' } });
    expect(settledProposal('p1')).toBe('r1');

    store.reset('p1');
    expect(settledProposal('p1')).toBe('r2');
    expect(settledProposal('p2')).toBeNull();
  });
});
