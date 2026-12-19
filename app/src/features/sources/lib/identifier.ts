import type { BibliographyLookup } from '@/api/types';

export type IdentifierKind = 'doi' | 'isbn' | 'arxiv' | 'bibtex';

export interface DetectedIdentifier {
  kind: IdentifierKind;
  /** What to send as the lookup's one field: the bare identifier, or the whole BibTeX entry. */
  value: string;
}

export const IDENTIFIER_LABELS: Record<IdentifierKind, string> = {
  doi: 'DOI',
  isbn: 'ISBN',
  arxiv: 'arXiv ID',
  bibtex: 'BibTeX',
};

const BIBTEX = /^@[a-z]+\s*[{(]/i;
// A DOI on its own, as `doi:…`, or as a doi.org link.
const DOI = /^(?:doi:\s*|https?:\/\/(?:dx\.)?doi\.org\/)?(10\.\d{4,9}\/\S+)$/i;
// `2101.00001`, `2101.00001v2`, `arXiv:…`, an arxiv.org abs/pdf link, or an old-style
// `math.GT/0309136` / `hep-th/9901001`.
const ARXIV =
  /^(?:arxiv:\s*|https?:\/\/(?:www\.)?arxiv\.org\/(?:abs|pdf)\/)?(\d{4}\.\d{4,5}(?:v\d+)?|[a-z-]+(?:\.[a-z]{2})?\/\d{7}(?:v\d+)?)(?:\.pdf)?$/i;
const ISBN_PREFIX = /^isbn(?:-1[03])?:?\s*/i;

/** `digits` is nine digits and a final digit or X (the caller's pattern guarantees it). */
function isbn10Valid(digits: string): boolean {
  let sum = 0;
  for (let i = 0; i < 10; i += 1) {
    const char = digits[i]!;
    sum += (char === 'X' || char === 'x' ? 10 : Number(char)) * (10 - i);
  }
  return sum % 11 === 0;
}

function isbn13Valid(digits: string): boolean {
  if (!/^97[89]/.test(digits)) return false;
  let sum = 0;
  for (let i = 0; i < 13; i += 1) sum += Number(digits[i]) * (i % 2 === 0 ? 1 : 3);
  return sum % 10 === 0;
}

function normalizeIsbn(text: string): string | null {
  const compact = text.replace(ISBN_PREFIX, '').replace(/[\s-]/g, '');
  if (/^\d{9}[\dXx]$/.test(compact) && isbn10Valid(compact)) return compact.toUpperCase();
  if (/^\d{13}$/.test(compact) && isbn13Valid(compact)) return compact;
  return null;
}

/**
 * Recognises what the user pasted into the record's quick-fill: a BibTeX entry, a DOI, an arXiv
 * id or an ISBN (with its checksum). `null` when it is none of them. The API validates again; this
 * only decides which of `BibliographyLookup`'s fields to send.
 */
export function detectIdentifier(input: string): DetectedIdentifier | null {
  const text = input.trim();
  if (!text) return null;
  if (BIBTEX.test(text)) return { kind: 'bibtex', value: text };
  const doi = DOI.exec(text);
  if (doi) return { kind: 'doi', value: doi[1]!.replace(/[.,;]+$/, '') };
  const arxiv = ARXIV.exec(text);
  if (arxiv) return { kind: 'arxiv', value: arxiv[1]! };
  const isbn = normalizeIsbn(text);
  if (isbn) return { kind: 'isbn', value: isbn };
  return null;
}

export function lookupBody({ kind, value }: DetectedIdentifier): BibliographyLookup {
  return { [kind]: value };
}
