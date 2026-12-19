import { describe, expect, it } from 'vitest';

import type { CslItem } from '@/api/types';

import {
  draftFromRecord,
  emptyName,
  errorsFromValidation,
  firstInvalidField,
  MAX_CSL_NAMES,
  MAX_CSL_TEXT_CHARS,
  recordFromDraft,
  sameRecord,
  toggleOrganisation,
  validateDraft,
  visibleFields,
  type RecordDraft,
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
    expect(record.issued).toEqual({ 'date-parts': [[1983, 7, 1]] });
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

  it("keeps a name's suffix and particles when the name is edited", () => {
    const draft = draftFromRecord({
      type: 'book',
      title: 'T',
      author: [
        {
          family: 'Gogh',
          given: 'Vincent',
          'non-dropping-particle': 'van',
          suffix: 'Jr.',
        },
        { family: 'Poussin', given: 'Charles', 'dropping-particle': 'de la Vallée' },
      ],
    });
    expect(draft.authors[0]!.family).toBe('van Gogh');
    draft.authors[0] = { ...draft.authors[0]!, given: 'Vincent Willem' };
    draft.authors[1] = { ...draft.authors[1]!, family: 'Poussin-Vallée' };
    expect(recordFromDraft(draft).author).toEqual([
      { family: 'Gogh', given: 'Vincent Willem', 'non-dropping-particle': 'van', suffix: 'Jr.' },
      { family: 'Poussin-Vallée', given: 'Charles', 'dropping-particle': 'de la Vallée' },
    ]);
  });

  it('drops a particle the edited family name no longer starts with', () => {
    const draft = draftFromRecord(LAMPORT);
    draft.authors[1] = { ...draft.authors[1]!, family: 'Gogh' };
    expect(recordFromDraft(draft).author?.[1]).toEqual({ family: 'Gogh', given: 'Vincent' });
  });

  it('changes only the year of a full date or a range', () => {
    const draft = draftFromRecord({
      type: 'book',
      title: 'T',
      issued: {
        'date-parts': [
          [2019, 5, 17],
          [2020, 1],
        ],
        season: 2,
      },
    });
    draft.year = '2018';
    expect(recordFromDraft(draft).issued).toEqual({
      'date-parts': [
        [2018, 5, 17],
        [2020, 1],
      ],
      season: 2,
    });
  });

  it('dates a record by its new year when its date had no parts', () => {
    const draft = draftFromRecord({ type: 'book', title: 'T', issued: { literal: 'Spring' } });
    draft.year = '2020';
    expect(recordFromDraft(draft).issued).toEqual({ 'date-parts': [[2020]] });
  });

  it('carries the name across when a row flips between person and organisation', () => {
    const person = { ...emptyName(), family: 'Doe', given: 'Jane' };
    const organisation = toggleOrganisation(person);
    expect(organisation).toMatchObject({ organisation: true, literal: 'Jane Doe' });
    expect(toggleOrganisation(organisation)).toMatchObject({
      organisation: false,
      family: 'Doe',
      given: 'Jane',
    });
    const renamed = toggleOrganisation({ ...organisation, literal: 'SRI International' });
    expect(renamed).toMatchObject({ organisation: false, family: 'SRI International', given: '' });

    const draft: RecordDraft = { ...draftFromRecord(null), title: 'T', authors: [organisation] };
    expect(recordFromDraft(draft).author).toEqual([{ literal: 'Jane Doe' }]);
  });

  it('keeps a person named only by a given name a person', () => {
    const draft = draftFromRecord(null);
    draft.title = 'T';
    draft.authors = [{ ...emptyName(), given: 'Plato' }];
    const saved = recordFromDraft(draft);
    expect(saved.author).toEqual([{ family: 'Plato' }]);
    expect(draftFromRecord(saved).authors[0]).toMatchObject({
      organisation: false,
      family: 'Plato',
    });
  });

  it('bounds text variables and authors like the API, first error in form order', () => {
    const draft = draftFromRecord(null);
    draft.title = 'x'.repeat(MAX_CSL_TEXT_CHARS + 1);
    draft.fields.publisher = 'y'.repeat(MAX_CSL_TEXT_CHARS + 1);
    draft.authors = Array.from({ length: MAX_CSL_NAMES + 1 }, () => emptyName());
    const errors = validateDraft(draft);
    expect(errors).toEqual({
      title: `At most ${MAX_CSL_TEXT_CHARS} characters`,
      publisher: `At most ${MAX_CSL_TEXT_CHARS} characters`,
      authors: `At most ${MAX_CSL_NAMES} authors`,
    });
    expect(firstInvalidField(errors)).toBe('title');
  });

  it("reads the API's 422 into the fields it names", () => {
    expect(
      errorsFromValidation([
        {
          loc: ['body', 'bibRecord'],
          msg: 'Value error, `publisher` is longer than 2000 characters',
        },
        { loc: ['body', 'bibRecord'], msg: 'Value error, at most 200 names per role' },
      ]),
    ).toEqual({ publisher: 'At most 2000 characters', authors: 'At most 200 authors' });
    expect(
      errorsFromValidation([{ msg: 'Value error, `ISSN` is longer than 2000 characters' }]),
    ).toBeNull();
    expect(errorsFromValidation('Validation Failed')).toBeNull();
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
