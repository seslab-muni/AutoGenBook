import type { CslItem, CslName, Source } from '@/api/types';
import { fold } from '@/lib/text-match';

/** A name's sort part: a person's family name (with its particle), or an organisation. */
export function nameFamily(name: CslName): string {
  if (name.literal) return name.literal;
  return [name['non-dropping-particle'], name.family].filter(Boolean).join(' ');
}

/** "Lamport", "Lamport & Shostak", "Lamport et al." */
export function shortAuthors(names: readonly CslName[] | null | undefined): string {
  const families = (names ?? []).map(nameFamily).filter(Boolean);
  if (families.length === 0) return '';
  if (families.length === 1) return families[0]!;
  if (families.length === 2) return `${families[0]} & ${families[1]}`;
  return `${families[0]} et al.`;
}

export function issuedYear(record: Pick<CslItem, 'issued'>): number | undefined {
  return record.issued?.['date-parts']?.[0]?.[0];
}

/**
 * A source's reference in one line for the sources table: "Lamport & Shostak (1982)" from its
 * record, the record's title when it names no one, the legacy free-text authors/year otherwise.
 */
export function referenceSummary(source: Pick<Source, 'bibRecord' | 'authors' | 'year'>): string {
  const record = source.bibRecord;
  if (record) {
    const who = shortAuthors(record.author) || shortAuthors(record.editor) || record.title;
    const year = issuedYear(record);
    return year ? `${who} (${year})` : who;
  }
  if (!source.authors) return '';
  return source.year ? `${source.authors} (${source.year})` : source.authors;
}

/** Everything the record says, in one line, for a hover title and for search. */
export function referenceText(record: CslItem): string {
  const names = (record.author ?? [])
    .map((name) => name.literal ?? [name.given, nameFamily(name)].filter(Boolean).join(' '))
    .join(', ');
  const year = issuedYear(record);
  return [
    names,
    year ? `(${year})` : '',
    record.title,
    record['container-title'],
    record.publisher,
    record.DOI ? `doi:${record.DOI}` : '',
    record.ISBN ? `ISBN ${record.ISBN}` : '',
  ]
    .filter(Boolean)
    .join('. ');
}

/** What a sources search matches against: the file name, the record, the legacy authors. */
export function sourceSearchText(
  source: Pick<Source, 'name' | 'bibRecord' | 'authors' | 'description'>,
): string {
  return [
    source.name,
    source.bibRecord ? referenceText(source.bibRecord) : '',
    source.authors,
    source.description,
  ]
    .filter(Boolean)
    .map((part) => fold(part!))
    .join(' ');
}
