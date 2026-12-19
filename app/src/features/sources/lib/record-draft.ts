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

/** Mirrors the API's bounds on a record a user sends (`api/presentation/schemas/sources.py`'s
 * `MAX_CSL_NAMES` and `MAX_CSL_TEXT_CHARS`, the engine's `normalize_item` limits). */
export const MAX_CSL_NAMES = 200;
export const MAX_CSL_TEXT_CHARS = 2000;

export interface NameDraft {
  /** React key; not part of the record. */
  key: string;
  /** An organisation is one `literal` name; a person is `family` + `given`. */
  organisation: boolean;
  /** As shown: a `non-dropping-particle` leads it (`van Gogh`). */
  family: string;
  given: string;
  literal: string;
  /** The record's name this row shows: kept as is while the row is unedited, and its other parts
   * (suffix, particles) kept when a person's name is edited. */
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

function isOrganisation(name: CslName): boolean {
  return Boolean(name.literal) && !name.family;
}

function shownFamily(name: CslName): string {
  return [name['non-dropping-particle'], name.family].filter(Boolean).join(' ');
}

function personText(name: Pick<NameDraft, 'family' | 'given'>): string {
  return [name.given.trim(), name.family.trim()].filter(Boolean).join(' ');
}

function toNameDraft(name: CslName): NameDraft {
  if (isOrganisation(name)) {
    return { ...emptyName(true), literal: name.literal ?? '', base: name };
  }
  return { ...emptyName(), family: shownFamily(name), given: name.given ?? '', base: name };
}

/** Flips a row between a person and an organisation, carrying its text across: a person's name
 * becomes the organisation's, and an organisation's name the family name (or the person's own
 * parts again, when the organisation still reads as they did). */
export function toggleOrganisation(name: NameDraft): NameDraft {
  if (!name.organisation) {
    return { ...name, organisation: true, literal: personText(name) };
  }
  const literal = name.literal.trim();
  if (literal === personText(name)) return { ...name, organisation: false };
  return { ...name, organisation: false, family: literal, given: '' };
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

/** A field the form can mark invalid: the year, the title, the authors, or a text variable. */
export type DraftField = 'year' | 'title' | 'authors' | RecordField;

/** The form's fields in the order it shows them, so the first error found can take focus. */
export const DRAFT_FIELD_ORDER: readonly DraftField[] = [
  'year',
  'title',
  'authors',
  ...RECORD_FIELDS,
];

export type DraftErrors = Partial<Record<DraftField, string>>;

const TOO_LONG = `At most ${MAX_CSL_TEXT_CHARS} characters`;

/** Mirrors the API's checks (`CslItemInput`): a type and a title; a year is four digits; text
 * variables and name lists within the API's bounds. */
export function validateDraft(draft: RecordDraft): DraftErrors {
  const errors: DraftErrors = {};
  if (!draft.title.trim()) errors.title = 'Required';
  else if (draft.title.trim().length > MAX_CSL_TEXT_CHARS) errors.title = TOO_LONG;
  if (draft.year.trim() && !/^\d{4}$/.test(draft.year.trim())) errors.year = 'Four digits';
  if (draft.authors.length > MAX_CSL_NAMES) errors.authors = `At most ${MAX_CSL_NAMES} authors`;
  for (const field of RECORD_FIELDS) {
    if (draft.fields[field].trim().length > MAX_CSL_TEXT_CHARS) errors[field] = TOO_LONG;
  }
  return errors;
}

/** The first field with an error, in the form's order. */
export function firstInvalidField(errors: DraftErrors): DraftField | undefined {
  return DRAFT_FIELD_ORDER.find((field) => errors[field]);
}

/**
 * The fields a 422 from saving the record points at, read from its validation errors (`detail`
 * is pydantic's error list): a text variable over the length bound, or too many names. `null` when
 * it names none of the form's fields.
 */
export function errorsFromValidation(detail: unknown): DraftErrors | null {
  if (!Array.isArray(detail)) return null;
  const errors: DraftErrors = {};
  for (const entry of detail as unknown[]) {
    const message =
      typeof entry === 'object' && entry !== null && 'msg' in entry && typeof entry.msg === 'string'
        ? entry.msg
        : '';
    const tooLong = /`([^`]+)` is longer than (\d+) characters/.exec(message);
    const field = tooLong?.[1] as DraftField | undefined;
    if (tooLong && field && (field === 'title' || RECORD_FIELDS.includes(field as RecordField))) {
      errors[field] = `At most ${tooLong[2]} characters`;
    }
    const tooMany = /at most (\d+) names per role/.exec(message);
    if (tooMany) errors.authors = `At most ${tooMany[1]} authors`;
  }
  return Object.keys(errors).length > 0 ? errors : null;
}

function toName(draft: NameDraft): CslName | null {
  const { base } = draft;
  if (base) {
    const shown = toNameDraft(base);
    const unedited =
      shown.organisation === draft.organisation &&
      shown.family === draft.family &&
      shown.given === draft.given &&
      shown.literal === draft.literal;
    if (unedited) return base;
  }
  if (draft.organisation) {
    const literal = draft.literal.trim();
    return literal ? { literal } : null;
  }
  // A person named once (in either box) is a family name alone, as CSL writes a mononym.
  const shownFamilyName = draft.family.trim() || draft.given.trim();
  if (!shownFamilyName) return null;
  const given = draft.family.trim() ? draft.given.trim() : '';
  // The base person's other parts (suffix, dropping particle) stay; its leading particle stays
  // separate while the shown family name still starts with it.
  const {
    literal: _literal,
    given: _given,
    family: _family,
    'non-dropping-particle': particle,
    ...rest
  } = base && !isOrganisation(base) ? base : ({} as CslName);
  void _literal;
  void _given;
  void _family;
  const keepsParticle = particle != null && shownFamilyName.startsWith(`${particle} `);
  const family = keepsParticle
    ? shownFamilyName.slice(particle.length + 1).trim()
    : shownFamilyName;
  return {
    ...rest,
    family,
    ...(given ? { given } : {}),
    ...(keepsParticle ? { 'non-dropping-particle': particle } : {}),
  };
}

/** The record's `issued` with its (first) year replaced; a month, day, range end or season stay. */
function withYear(issued: CslDate | null | undefined, year: number): CslDate {
  const parts = issued?.['date-parts'];
  if (!parts?.length) {
    const { literal: _literal, raw: _raw, ...rest } = issued ?? {};
    void _literal;
    void _raw;
    return { ...rest, 'date-parts': [[year]] };
  }
  const [first = [], ...others] = parts;
  return { ...issued, 'date-parts': [[year, ...first.slice(1)], ...others] };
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
    if (year) record.issued = withYear(draft.base?.issued, Number(year));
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
