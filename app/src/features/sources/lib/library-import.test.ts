import { describe, expect, it } from 'vitest';

import type { CslItem, LibraryPreviewEntry } from '@/api/types';

import { initialChoices, NO_FILE, recordsDiffer } from './library-import';

const record: CslItem = {
  id: 'a',
  type: 'book',
  title: 'Služby',
  author: [{ family: 'Novák', given: 'Jan' }],
};

function entry(over: Partial<LibraryPreviewEntry>): LibraryPreviewEntry {
  return { index: 0, record: { ...record }, ...over } as LibraryPreviewEntry;
}

describe('library import choices (issue #375)', () => {
  it('compares records whole, the citation key aside', () => {
    expect(recordsDiffer({ ...record }, { ...record, id: 'other' })).toBe(false);
    expect(
      recordsDiffer({ ...record }, { ...record, author: [{ family: 'Novák', given: 'Petr' }] }),
    ).toBe(true);
    expect(recordsDiffer({ ...record }, null)).toBe(true);
  });

  it('ticks a sure fill, waits on doubt and on replacing a confirmed record', () => {
    const source = (bibStatus: string, bibRecord: object | null = null) => ({
      id: 's',
      name: 'x.pdf',
      bibStatus,
      bibRecord,
    });
    const choices = initialChoices([
      entry({
        index: 0,
        match: { sourceId: 's', basis: 'doi', sure: true },
        source: source('missing') as never,
      }),
      entry({
        index: 1,
        match: { sourceId: 's', basis: 'title', sure: false },
        source: source('suggested') as never,
      }),
      entry({
        index: 2,
        match: { sourceId: 's', basis: 'doi', sure: true },
        source: source('verified', { ...record, title: 'X' }) as never,
      }),
      entry({ index: 3 }),
      entry({ index: 4, listedEntryId: 'e' }),
    ]);
    expect(choices).toEqual({
      0: { target: 's', apply: true, expectedStatus: 'missing' },
      1: { target: 's', apply: false, expectedStatus: 'suggested' },
      2: { target: 's', apply: false, expectedStatus: 'verified' },
      3: { target: NO_FILE, apply: true },
      4: { target: NO_FILE, apply: false },
    });
  });
});
