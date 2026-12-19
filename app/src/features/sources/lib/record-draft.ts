import type { CslDate, CslItem, CslName, CslType, SourceType } from '@/api/types';

/** The text variables the record editor offers, keyed by their CSL names. */
export type RecordField =
  | 'container-title'
  | 'publisher'
  | 'publisher-place'
  | 'volume'
  | 'issue'
  | 'page'
  | 'DOI'
  | 'ISBN'
  | 'URL';

export const RECORD_FIELDS: readonly RecordField[] = [
  'container-title',
  'publisher',
  'publisher-place',
  'volume',
  'issue',
  'page',
  'DOI',
  'ISBN',
  'URL',
];

export interface NameDraft {
  /** React key; not part of the record. */
  key: string;
  /** An organisation is one `literal` name; a person is `family` + `given`. */
  organisation: boolean;
  family: string;
  given: string;
  literal: string;
  /** The record's name this row shows; kept as is (particles, suffix) while the row is unedited. */
  base?: CslName;
}

export interface RecordDraft {
  type: CslType;
  title: string;
  authors: NameDraft[];
  year: string;
  /** `YYYY-MM-DD`, for web pages. */
  accessed: string;
  fields: Record<RecordField, string>;
  /** The record the draft started from: variables the editor does not show (and a full `issued`
   * date whose year is unchanged) are kept from it on save. */
  base: CslItem | null;
}

/** The CSL types the type select offers, most common first; a record of another type keeps it. */
export const COMMON_TYPES: readonly { type: CslType; label: string }[] = [
  { type: 'article-journal', label: 'Journal article' },
  { type: 'book', label: 'Book' },
  { type: 'chapter', label: 'Book chapter' },
  { type: 'paper-conference', label: 'Conference paper' },
  { type: 'article', label: 'Preprint' },
  { type: 'report', label: 'Report' },
  { type: 'thesis', label: 'Thesis' },
  { type: 'webpage', label: 'Web page' },
  { type: 'speech', label: 'Talk or slides' },
  { type: 'dataset', label: 'Dataset' },
  { type: 'software', label: 'Software' },
  { type: 'standard', label: 'Standard' },
  { type: 'article-magazine', label: 'Magazine article' },
  { type: 'article-newspaper', label: 'Newspaper article' },
  { type: 'post-weblog', label: 'Blog post' },
  { type: 'document', label: 'Document' },
];

const ARTICLE: readonly RecordField[] = [
  'container-title',
  'volume',
  'issue',
  'page',
  'DOI',
  'URL',
];
const PUBLISHED: readonly RecordField[] = ['publisher', 'publisher-place', 'DOI', 'URL'];
const WEB: readonly RecordField[] = ['container-title', 'URL'];

/** The variables a type usually carries; any other one shows only while it has a value. */
const FIELDS_BY_TYPE: Partial<Record<CslType, readonly RecordField[]>> = {
  'article-journal': ARTICLE,
  'article-magazine': ARTICLE,
  'article-newspaper': ['container-title', 'page', 'URL'],
  article: ['container-title', 'DOI', 'URL'],
  book: ['publisher', 'publisher-place', 'ISBN', 'DOI', 'URL'],
  chapter: ['container-title', 'publisher', 'publisher-place', 'page', 'ISBN', 'DOI'],
  'paper-conference': ['container-title', 'publisher', 'publisher-place', 'page', 'DOI', 'URL'],
  report: PUBLISHED,
  thesis: PUBLISHED,
  standard: PUBLISHED,
  document: PUBLISHED,
  dataset: ['publisher', 'DOI', 'URL'],
  software: ['publisher', 'DOI', 'URL'],
  speech: ['publisher-place', 'URL'],
  webpage: WEB,
  'post-weblog': WEB,
};

const ACCESSED_TYPES: ReadonlySet<CslType> = new Set(['webpage', 'post-weblog', 'post']);

/** What a type calls its `container-title` and `publisher`. */
export function fieldLabel(field: RecordField, type: CslType): string {
  if (field === 'container-title') {
    const byType: Partial<Record<CslType, string>> = {
      'article-journal': 'Journal',
      'article-magazine': 'Magazine',
      'article-newspaper': 'Newspaper',
      article: 'Repository',
      chapter: 'Book title',
      'paper-conference': 'Proceedings',
      webpage: 'Website',
      'post-weblog': 'Blog',
    };
    return byType[type] ?? 'Container title';
  }
  if (field === 'publisher') {
    if (type === 'thesis') return 'University';
    if (type === 'report' || type === 'standard') return 'Institution';
    return 'Publisher';
  }
  const labels: Record<Exclude<RecordField, 'container-title' | 'publisher'>, string> = {
    'publisher-place': 'Place',
    volume: 'Volume',
    issue: 'Issue',
    page: 'Pages',
    DOI: 'DOI',
    ISBN: 'ISBN',
    URL: 'URL',
  };
  return labels[field];
}

export function visibleFields(draft: RecordDraft): RecordField[] {
  const usual = FIELDS_BY_TYPE[draft.type] ?? RECORD_FIELDS;
  return RECORD_FIELDS.filter((field) => usual.includes(field) || draft.fields[field] !== '');
}

export function showsAccessed(draft: RecordDraft): boolean {
  return ACCESSED_TYPES.has(draft.type) || draft.accessed !== '';
}

let nameKeySeq = 0;
function nameKey(): string {
  nameKeySeq += 1;
  return `name-${nameKeySeq}`;
}

export function emptyName(organisation = false): NameDraft {
  return { key: nameKey(), organisation, family: '', given: '', literal: '' };
}

function toNameDraft(name: CslName): NameDraft {
  if (name.literal && !name.family) {
    return { ...emptyName(true), literal: name.literal, base: name };
  }
  const family = [name['non-dropping-particle'], name.family].filter(Boolean).join(' ');
  return { ...emptyName(), family, given: name.given ?? '', base: name };
}

function dateToIso(date: CslDate | null | undefined): string {
  const [year, month, day] = date?.['date-parts']?.[0] ?? [];
  if (!year || !month || !day) return '';
  return `${String(year).padStart(4, '0')}-${String(month).padStart(2, '0')}-${String(day).padStart(2, '0')}`;
}

/** The type a new record of a source of this kind starts as. */
const TYPE_FOR_SOURCE: Partial<Record<SourceType, CslType>> = {
  pdf: 'article-journal',
  arxiv: 'article',
  book: 'book',
  ppt: 'speech',
  slides: 'speech',
  url: 'webpage',
  dataset: 'dataset',
};

export function defaultType(sourceType: SourceType): CslType {
  return TYPE_FOR_SOURCE[sourceType] ?? 'document';
}

export function draftFromRecord(
  record: CslItem | null | undefined,
  type: CslType = 'article-journal',
): RecordDraft {
  const fields = Object.fromEntries(
    RECORD_FIELDS.map((field) => [field, record?.[field] ?? '']),
  ) as Record<RecordField, string>;
  const year = record?.issued?.['date-parts']?.[0]?.[0];
  return {
    type: record?.type ?? type,
    title: record?.title ?? '',
    authors: (record?.author ?? []).map(toNameDraft),
    year: year ? String(year) : '',
    accessed: dateToIso(record?.accessed),
    fields,
    base: record ?? null,
  };
}

export interface DraftErrors {
  title?: string;
  year?: string;
}

/** Mirrors the API's checks (`CslItemInput`): a type and a title; a year is four digits. */
export function validateDraft(draft: RecordDraft): DraftErrors {
  const errors: DraftErrors = {};
  if (!draft.title.trim()) errors.title = 'Required';
  if (draft.year.trim() && !/^\d{4}$/.test(draft.year.trim())) errors.year = 'Four digits';
  return errors;
}

function toName(draft: NameDraft): CslName | null {
  if (draft.base) {
    const shown = toNameDraft(draft.base);
    const unedited =
      shown.organisation === draft.organisation &&
      shown.family === draft.family &&
      shown.given === draft.given &&
      shown.literal === draft.literal;
    if (unedited) return draft.base;
  }
  if (draft.organisation) {
    const literal = draft.literal.trim();
    return literal ? { literal } : null;
  }
  const family = draft.family.trim();
  const given = draft.given.trim();
  if (!family) return given ? { literal: given } : null;
  return given ? { family, given } : { family };
}

/** The record to `PATCH` as `bibRecord`: the base record's other variables, the draft's values,
 * empty values left out. The API sets `id` itself. */
export function recordFromDraft(draft: RecordDraft): CslItem {
  const record: Record<string, unknown> = {
    ...draft.base,
    type: draft.type,
    title: draft.title.trim(),
  };
  delete record.id;

  const authors = draft.authors.map(toName).filter((name): name is CslName => name !== null);
  if (authors.length) record.author = authors;
  else delete record.author;

  // A date the draft shows unchanged keeps the record's own form (a full date, a range, a literal).
  const initial = draftFromRecord(draft.base);
  const year = draft.year.trim();
  if (year !== initial.year) {
    if (year) record.issued = { 'date-parts': [[Number(year)]] };
    else delete record.issued;
  }
  const accessed = draft.accessed.trim();
  if (accessed !== initial.accessed) {
    if (accessed) record.accessed = { 'date-parts': [accessed.split('-').map(Number)] };
    else delete record.accessed;
  }

  for (const field of RECORD_FIELDS) {
    const value = draft.fields[field].trim();
    if (value) record[field] = value;
    else delete record[field];
  }
  return record as CslItem;
}

/** Whether two drafts save as the same record. */
export function sameRecord(a: RecordDraft, b: RecordDraft): boolean {
  return (
    JSON.stringify(sortKeys(recordFromDraft(a))) === JSON.stringify(sortKeys(recordFromDraft(b)))
  );
}

function sortKeys(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(sortKeys);
  if (value && typeof value === 'object') {
    return Object.fromEntries(
      Object.entries(value)
        .filter(([, v]) => v !== null && v !== undefined)
        .sort(([a], [b]) => a.localeCompare(b))
        .map(([k, v]) => [k, sortKeys(v)]),
    );
  }
  return value;
}
