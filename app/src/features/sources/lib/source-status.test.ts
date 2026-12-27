import { describe, expect, it } from 'vitest';

import type { SourceJob } from '@/api/types';

import {
  figuresNote,
  needsAttention,
  RECORD_STATE_PRESENTATION,
  recordLabel,
  recordState,
} from './source-status';

function job(changes: Partial<SourceJob>): SourceJob {
  return {
    id: 'job-1',
    kind: 'bibliography',
    status: 'succeeded',
    attempts: 3,
    maxAttempts: 3,
    error: null,
    reason: null,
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

  it('shows a file no model read for want of a key with a key and the reason', () => {
    const note = 'no usable LLM API key to read the file with';
    const source = { bibStatus: 'missing' as const, jobs: [job({ reason: 'no_llm_key', note })] };
    expect(recordState(source)).toBe('nokey');
    expect(recordLabel(source)).toBe(`No record: ${note}`);
    expect(needsAttention('nokey')).toBe(true);
    expect(RECORD_STATE_PRESENTATION.nokey.icon).not.toBe(RECORD_STATE_PRESENTATION.missing.icon);
    // A record found without the model needs no explanation.
    expect(recordState({ ...source, bibStatus: 'verified' })).toBe('verified');
  });

  it('says why figures were left undescribed', () => {
    const note = 'not described yet: no usable LLM API key; a run describes them';
    expect(figuresNote({ jobs: [job({ kind: 'figures', reason: 'no_llm_key', note })] })).toBe(
      note,
    );
    expect(figuresNote({ jobs: [job({ kind: 'figures' })] })).toBeNull();
    expect(figuresNote({ jobs: [job({ reason: 'no_llm_key', note })] })).toBeNull();
  });

  it('names a failed lookup with its error', () => {
    expect(
      recordLabel({
        bibStatus: 'missing',
        jobs: [job({ status: 'failed', error: 'the file could not be read' })],
      }),
    ).toBe('Record lookup failed: the file could not be read');
  });

  it('shows a scan that gave the lookup no text with its own icon and reason', () => {
    const note = 'a scan without a text layer, and OCR is off';
    for (const reason of ['scan', 'ocr_failed', 'ocr_language'] as const) {
      const source = { bibStatus: 'missing' as const, jobs: [job({ reason, note })] };
      expect(recordState(source)).toBe('unread');
      expect(recordLabel(source)).toBe(`No record: ${note}`);
    }
    expect(needsAttention('unread')).toBe(true);
    expect(RECORD_STATE_PRESENTATION.unread.icon).not.toBe(RECORD_STATE_PRESENTATION.missing.icon);
    // The services' silence is not a scan; a record found from a poor reading needs no reason.
    expect(
      recordState({ bibStatus: 'missing', jobs: [job({ reason: 'lookups_unanswered' })] }),
    ).toBe('missing');
    expect(recordState({ bibStatus: 'verified', jobs: [job({ reason: 'scan' })] })).toBe(
      'verified',
    );
  });
});
