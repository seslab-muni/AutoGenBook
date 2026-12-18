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
const LATEX = String.raw`\\cite\{([^}]+)\}`;
const ENGINE = String.raw`(?<![!\p{L}\p{N}_\]\\])\[(${KEY}(?:\s*[,;]\s*${KEY})*)\](?![(\[])`;
const CITE_PATTERN = new RegExp(`${PANDOC}|${LATEX}|${ENGINE}`, 'gu');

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
    const [whole, pandoc, latex, engine] = match;
    const keys = splitKeys(pandoc ?? latex ?? engine ?? '');
    if (keys.length === 0 || (engine !== undefined && !keys.every(isEngineKey))) continue;
    if (escapedAt(match.index)) continue;
    out.push({ index: match.index, length: whole.length, keys });
  }
  return out;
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

/** The marker that cites a whole source (`engine.retrieval.ids.source_marker`). */
export function sourceMarker(kbSourceId: string): string {
  return `[kb_${kbSourceId}]`;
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
): CitationDisplay {
  const parsed = parseKbKey(key);
  const sourceId = parsed?.sourceId ?? citation?.kbSourceId;
  const name = (sourceId ? sourceNames.get(sourceId) : undefined) ?? citation?.sourceDoc;
  let locator: string | null = null;
  if (parsed?.kind === 'page' || parsed?.kind === 'slide') {
    locator = `${parsed.kind === 'page' ? 'p.' : 'slide'} ${parsed.number}`;
  } else if (citation?.pageNumber != null) {
    locator = `p. ${citation.pageNumber}`;
  }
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
