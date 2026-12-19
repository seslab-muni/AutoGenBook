import type { RagCitation } from '@/features/editor/lib/rag-citation';

/**
 * The citation markers section Markdown carries, read the way the engine reads them
 * (`engine/assemble/citations.py`: `_BRACKET_RE`, `KEY_PREFIXES`; `engine/retrieval/ids.py:
 * parse_kb_key`): one or more keys in square brackets (`[kb_<source>_page_3_1]`,
 * `[kb_a; web_b]`), every key starting with a known prefix, the bracket neither glued to a word nor
 * followed by `(` or `[` (a link). Legacy content also cites with `[@key]` and `\cite{key}`.
 */
const KEY_PREFIXES = ['kb_', 'web_', 'RID:', 'ref_', 'doi:', 'rw_'] as const;
const KEY = '[A-Za-z0-9_.:\\-]+';

const PANDOC = String.raw`\[@([^\]]+)\]`;
// `\cite{a,b}`, `\citep`/`\citet`, starred, with an optional `[...]` note (engine `_LATEX_CITE_RE`).
const LATEX = String.raw`\\cite[pt]?\*?(?:\[[^\]]*\])?\{([^{}]*)\}`;
// `\footnote{Source: key}` / `Zdroj:` (engine `_FOOTNOTE_RE`); only its prefixed keys cite.
const FOOTNOTE = String.raw`\\footnote\{\s*(?:[Ss][Oo][Uu][Rr][Cc][Ee]|[Zz][Dd][Rr][Oo][Jj])\s*:\s*([^{}]*)\}`;
const ENGINE = String.raw`(?<![!\p{L}\p{N}_\]\\])\[(${KEY}(?:\s*[,;]\s*${KEY})*)\](?![(\[])`;
const CITE_PATTERN = new RegExp(`${PANDOC}|${LATEX}|${FOOTNOTE}|${ENGINE}`, 'gu');

function splitKeys(raw: string): string[] {
  return raw
    .split(/[,;]/)
    .map((part) => part.trim().replace(/^@/, ''))
    .filter(Boolean);
}

const isEngineKey = (key: string) => KEY_PREFIXES.some((prefix) => key.startsWith(prefix));

/** One citation token in a text: its extent and the keys it lists (`[a; b]` is one token, two keys). */
export interface CitationMatch {
  index: number;
  length: number;
  keys: string[];
}

/**
 * Every citation marker in `value`, in order. `escapedAt(i)` tells whether the source has a
 * backslash before `value[i]` (Markdown drops it, so `\[kb_…]` reads as `[kb_…]`): such a bracket is
 * literal text, as for the engine.
 */
export function findCitations(
  value: string,
  escapedAt: (index: number) => boolean = () => false,
): CitationMatch[] {
  const out: CitationMatch[] = [];
  for (const match of value.matchAll(CITE_PATTERN)) {
    const [whole, pandoc, latex, footnote, engine] = match;
    const keys =
      footnote !== undefined
        ? splitKeys(footnote).filter(isEngineKey)
        : splitKeys(pandoc ?? latex ?? engine ?? '');
    if (keys.length === 0 || (engine !== undefined && !keys.every(isEngineKey))) continue;
    if (escapedAt(match.index)) continue;
    out.push({ index: match.index, length: whole.length, keys });
  }
  return out;
}

/**
 * Markers separated only by spaces on one line (`[a] [b]`, one bracket per key as the section
 * files store them) are one citation cluster of several keys, the later ones' repeated keys
 * dropped: the engine's `merge_adjacent` (`engine/assemble/citations.py`). An escaped marker
 * (`escapedAt`) is literal text and joins nothing.
 */
export function mergeAdjacent(
  value: string,
  matches: readonly CitationMatch[],
  escapedAt: (index: number) => boolean = () => false,
): CitationMatch[] {
  const out: CitationMatch[] = [];
  let previousEscaped = false;
  for (const match of matches) {
    const escaped = escapedAt(match.index);
    const prev = out.at(-1);
    if (prev && !escaped && !previousEscaped) {
      const gap = value.slice(prev.index + prev.length, match.index);
      if (/^ *$/.test(gap)) {
        out[out.length - 1] = {
          index: prev.index,
          length: match.index + match.length - prev.index,
          keys: [...prev.keys, ...match.keys.filter((key) => !prev.keys.includes(key))],
        };
        continue;
      }
    }
    out.push(match);
    previousEscaped = escaped;
  }
  return out;
}

/** The API's key for a cluster's rendering (`engine/assemble/citeproc.py:cluster_signature`). */
export function clusterSignature(keys: readonly string[]): string {
  return keys.join('|');
}

/** A parsed `kb_` key (`engine/retrieval/ids.py:parse_kb_key`). */
export interface KbKey {
  /** The engine's source id, `Source.kbSourceId`. */
  sourceId: string;
  kind: 'page' | 'slide' | 'chunk' | null;
  number: number | null;
  /** The chunk index; null for a marker that cites the source itself. */
  index: number | null;
}

const KB_KEY = /^kb_([a-z0-9_]+_[0-9a-f]{8})(?:_(?:(page|slide)_(\d+)|(chunk))(?:_(\d+))?)?$/;

export function parseKbKey(key: string): KbKey | null {
  const match = KB_KEY.exec(key.trim());
  if (!match) return null;
  const [, sourceId, locKind, number, chunk, index] = match;
  return {
    sourceId: sourceId!,
    kind: (locKind as 'page' | 'slide' | undefined) ?? (chunk ? 'chunk' : null),
    number: number !== undefined ? Number(number) : null,
    index: index !== undefined ? Number(index) : null,
  };
}

/**
 * The marker that cites a source, as a whole or at a page or slide
 * (`engine.retrieval.ids.source_marker`): `[kb_<id>]`, `[kb_<id>_page_12]`, `[kb_<id>_slide_3]`.
 */
export function sourceMarker(
  kbSourceId: string,
  locator?: { kind: 'page' | 'slide'; number: number },
): string {
  return locator ? `[kb_${kbSourceId}_${locator.kind}_${locator.number}]` : `[kb_${kbSourceId}]`;
}

/**
 * The short locator terms of a book language, as its CSL locale abbreviates "page" (`s.` in Czech,
 * `S.` in German) - the chips the API renders use the same - and its word for a slide.
 */
const LOCATOR_TERMS: Record<string, { page: string; slide: string }> = {
  cs: { page: 's.', slide: 'snímek' },
  sk: { page: 's.', slide: 'snímka' },
  en: { page: 'p.', slide: 'slide' },
  de: { page: 'S.', slide: 'Folie' },
  pl: { page: 's.', slide: 'slajd' },
  fr: { page: 'p.', slide: 'diapositive' },
  es: { page: 'p.', slide: 'diapositiva' },
  it: { page: 'p.', slide: 'diapositiva' },
  pt: { page: 'p.', slide: 'diapositivo' },
  nl: { page: 'p.', slide: 'dia' },
  hu: { page: 'o.', slide: 'dia' },
  uk: { page: 'с.', slide: 'слайд' },
};

export function locatorTerms(language: string | null | undefined): { page: string; slide: string } {
  return LOCATOR_TERMS[(language ?? '').toLowerCase().split(/[-_]/)[0] ?? ''] ?? LOCATOR_TERMS.en!;
}

/**
 * Where in its source a key points, in the book's language: `p. 3` / `s. 3` or `slide 2` from the
 * key, else the recorded page.
 */
export function keyLocator(
  key: string,
  citation: RagCitation | undefined,
  language?: string | null,
): string | null {
  const terms = locatorTerms(language);
  const parsed = parseKbKey(key);
  if (parsed?.kind === 'page' || parsed?.kind === 'slide') {
    return `${parsed.kind === 'page' ? terms.page : terms.slide} ${parsed.number}`;
  }
  return citation?.pageNumber != null ? `${terms.page} ${citation.pageNumber}` : null;
}

/** `Source.kbSourceId` -> the source's file name. */
export type SourceNames = ReadonlyMap<string, string>;

export const NO_SOURCE_NAMES: SourceNames = new Map();

export interface CitationDisplay {
  label: string;
  title: string;
  /** The key names a source of this project or a passage the last run recorded. */
  resolved: boolean;
}

/**
 * How a citation chip reads: the source's file name and the page (`report.pdf, p. 3`) or slide,
 * found through the key's `kbSourceId`; otherwise the passage the last run recorded; otherwise the
 * bare key, unresolved.
 */
export function describeCitation(
  key: string,
  citation: RagCitation | undefined,
  sourceNames: SourceNames,
  language?: string | null,
): CitationDisplay {
  const sourceId = parseKbKey(key)?.sourceId ?? citation?.kbSourceId;
  const name = (sourceId ? sourceNames.get(sourceId) : undefined) ?? citation?.sourceDoc;
  const locator = keyLocator(key, citation, language);
  if (!name) {
    return {
      label: key,
      title: `Citation "${key}" not found in this section's sources`,
      resolved: false,
    };
  }
  const label = locator ? `${name}, ${locator}` : name;
  return { label, title: citation?.sectionSnippet || label, resolved: true };
}
