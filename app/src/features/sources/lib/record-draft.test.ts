import { describe, expect, it } from 'vitest';

import type { CslItem } from '@/api/types';

import {
  draftFromRecord,
  emptyName,
  recordFromDraft,
  sameRecord,
  validateDraft,
  visibleFields,
} from './record-draft';

const LAMPORT: CslItem = {
  id: 'lamport_0000abcd',
  type: 'article-journal',
  title: 'The Byzantine Generals Problem',
  author: [
    { family: 'Lamport', given: 'Leslie' },
    { family: 'Gogh', given: 'Vincent', 'non-dropping-particle': 'van' },
  ],
  issued: { 'date-parts': [[1982, 7, 1]] },
  'container-title': 'ACM TOPLAS',
  DOI: '10.1145/357172.357176',
  ISSN: '0164-0925',
};

describe('record drafts', () => {
  it('saves an untouched record as it was, minus its id', () => {
    const draft = draftFromRecord(LAMPORT);
    const { id: _id, ...expected } = LAMPORT;
    void _id;
    expect(recordFromDraft(draft)).toEqual(expected);
    expect(sameRecord(draft, draftFromRecord(LAMPORT))).toBe(true);
  });

  it('applies edits and drops emptied variables, keeping the ones it does not show', () => {
    const draft = draftFromRecord(LAMPORT);
    draft.year = '1983';
    draft.fields.DOI = ' ';
    draft.authors = [draft.authors[0]!, { ...emptyName(true), literal: 'SRI International' }];
    const record = recordFromDraft(draft);
    expect(record.issued).toEqual({ 'date-parts': [[1983]] });
    expect(record.DOI).toBeUndefined();
    expect(record.ISSN).toBe('0164-0925');
    expect(record.author).toEqual([
      { family: 'Lamport', given: 'Leslie' },
      { literal: 'SRI International' },
    ]);
    expect(sameRecord(draft, draftFromRecord(LAMPORT))).toBe(false);
  });

  it('builds a new record from an empty draft, without empty author rows', () => {
    const draft = draftFromRecord(null, 'webpage');
    draft.title = 'Service science';
    draft.authors = [emptyName(), { ...emptyName(), family: 'Spohrer', given: 'Jim' }];
    draft.accessed = '2026-12-19';
    draft.fields.URL = 'https://example.org';
    expect(recordFromDraft(draft)).toEqual({
      type: 'webpage',
      title: 'Service science',
      author: [{ family: 'Spohrer', given: 'Jim' }],
      accessed: { 'date-parts': [[2026, 12, 19]] },
      URL: 'https://example.org',
    });
  });

  it('requires a title and a four-digit year, like the API', () => {
    const draft = draftFromRecord(null);
    draft.year = '82';
    expect(validateDraft(draft)).toEqual({ title: 'Required', year: 'Four digits' });
    draft.title = 'T';
    draft.year = '1982';
    expect(validateDraft(draft)).toEqual({});
  });

  it("shows a type's usual fields, and any other field that has a value", () => {
    const book = draftFromRecord({ type: 'book', title: 'B', volume: '2' });
    expect(visibleFields(book)).toEqual([
      'publisher',
      'publisher-place',
      'volume',
      'DOI',
      'ISBN',
      'URL',
    ]);
  });
});
