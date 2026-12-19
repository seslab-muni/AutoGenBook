import { describe, expect, it } from 'vitest';

import type { SourceJob } from '@/api/types';

import { recordLabel } from './source-status';

function job(changes: Partial<SourceJob>): SourceJob {
  return {
    id: 'job-1',
    kind: 'bibliography',
    status: 'succeeded',
    attempts: 3,
    maxAttempts: 3,
    error: null,
    note: null,
    availableAt: '2026-12-19T00:00:00Z',
    updatedAt: '2026-12-19T00:00:00Z',
    ...changes,
  };
}

describe('recordLabel', () => {
  it('says why a source has no record when the lookup could not reach the services', () => {
    const note = 'bibliographic services did not answer';
    expect(recordLabel({ bibStatus: 'missing', jobs: [job({ note })] })).toBe(`No record: ${note}`);
    expect(recordLabel({ bibStatus: 'missing', jobs: [job({})] })).toBe('No record');
  });

  it('names a failed lookup with its error', () => {
    expect(
      recordLabel({
        bibStatus: 'missing',
        jobs: [job({ status: 'failed', error: 'the file could not be read' })],
      }),
    ).toBe('Record lookup failed: the file could not be read');
  });
});
