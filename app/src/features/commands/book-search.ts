import type { BookSearchResult } from '@/api/types';
import { foldWithMap, fold, type Folded, type Range } from '@/lib/text-match';

/**
 * Search in the book's text (issue #291): words and phrases as typed, case- and
 * diacritic-insensitive, never fuzzy (in a mostly generated text scattered letters would match
 * anything). A hit starts at the beginning of a word and may end inside one, so "konsens" finds
 * "konsensu" (Czech inflects); the words of a phrase may be split by any whitespace, a line break
 * included.
 *
 * A hit has the shape the semantic search of #292 answers with (`POST /projects/{id}/search`), so
 * its passages can join the same list later (`mergeHits`): a section, offsets into its
 * `contentMarkdown` in UTF-16 code units, a plain snippet and how it was found.
 */
export interface BookHit {
  nodeId: string;
  sectionNumber: string;
  title: string;
  /** `[start, end)` in the section's `contentMarkdown`. */
  start: number;
  end: number;
  snippet: string;
  /** The hit's place in `snippet` (empty for a passage found by meaning, or a weak match). */
  snippetRanges: Range[];
  /**
   * `exact`: these words (in some form); `partial`: some of them (the server, while it cannot search
   * by meaning); `meaning`: found by the semantic index only; `both`; `weak`: one of the closest
   * passages, which the server lists when it found nothing else.
   */
  match: BookSearchResult['match'];
  /** A passage the server found: its text, which the editor finds again when it is opened. */
  passage?: string;
}

export interface SearchableSection {
  id: string;
  sectionNumber: string;
  title: string;
  contentMarkdown: string;
}

/** Shorter queries list nothing: two letters are in every section. */
export const MIN_QUERY_LENGTH = 3;
const MAX_HITS_PER_SECTION = 3;
const MAX_HITS = 100;
const CONTEXT_BEFORE = 50;
const CONTEXT_AFTER = 110;

// Folding a whole book takes a moment: once per section text (the outline query's objects are
// replaced when a section changes, so this never serves stale text).
const folded = new WeakMap<object, Folded>();

/**
 * `fold` with its way back. Most text keeps its length when folded (Czech and other Latin letters
 * lose only their marks), and then the positions are the same: no map is built.
 */
function foldSection(section: SearchableSection): Folded {
  const cached = folded.get(section);
  if (cached) return cached;
  const text = section.contentMarkdown;
  // (Only where no mark stands on its own: a decomposed accent shrinks, a Hangul syllable grows,
  // and the two could cancel out.)
  const quick = fold(text);
  const result =
    quick.length === text.length && !/\p{M}/u.test(text)
      ? { text: quick, source: [] as number[] }
      : foldWithMap(text);
  folded.set(section, result);
  return result;
}

function sourceAt(map: Folded, index: number): number {
  return map.source.length === 0 ? index : map.source[index]!;
}

function escapeRegExp(value: string): string {
  return value.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

/** The query as a pattern: its words in order, any whitespace between, starting at a word. */
export function queryPattern(query: string): RegExp | null {
  const words = fold(query).trim().split(/\s+/).filter(Boolean);
  if (words.join(' ').length < MIN_QUERY_LENGTH) return null;
  return new RegExp(`(?<![\\p{L}\\p{N}])${words.map(escapeRegExp).join('\\s+')}`, 'gu');
}

function snippetOf(
  text: string,
  start: number,
  end: number,
): Pick<BookHit, 'snippet' | 'snippetRanges'> {
  let from = Math.max(0, start - CONTEXT_BEFORE);
  let to = Math.min(text.length, end + CONTEXT_AFTER);
  // Whole words at both ends.
  if (from > 0) {
    const space = text.indexOf(' ', from);
    if (space >= 0 && space < start) from = space + 1;
  }
  if (to < text.length) {
    const space = text.lastIndexOf(' ', to);
    if (space > end) to = space;
  }
  const raw = text.slice(from, to);
  // One line: whitespace runs become one space, and the hit's place moves with them.
  let snippet = '';
  let hitStart = 0;
  let hitEnd = 0;
  for (let i = 0; i < raw.length; i += 1) {
    if (from + i === start) hitStart = snippet.length;
    if (from + i === end) hitEnd = snippet.length;
    const char = raw[i]!;
    if (/\s/.test(char)) {
      if (!snippet.endsWith(' ')) snippet += ' ';
    } else snippet += char;
  }
  if (from + raw.length === end) hitEnd = snippet.length;
  const prefix = from > 0 ? '…' : '';
  const suffix = to < text.length ? '…' : '';
  return {
    snippet: `${prefix}${snippet}${suffix}`,
    snippetRanges: [[hitStart + prefix.length, hitEnd + prefix.length]],
  };
}

/** The exact hits of `query` in `sections`, in book order, a few per section at most. */
export function searchBook(sections: readonly SearchableSection[], query: string): BookHit[] {
  const pattern = queryPattern(query);
  if (!pattern) return [];
  const hits: BookHit[] = [];
  for (const section of sections) {
    const map = foldSection(section);
    pattern.lastIndex = 0;
    let count = 0;
    for (let match = pattern.exec(map.text); match; match = pattern.exec(map.text)) {
      const start = sourceAt(map, match.index);
      const end = sourceAt(map, match.index + match[0].length);
      hits.push({
        nodeId: section.id,
        sectionNumber: section.sectionNumber,
        title: section.title,
        start,
        end,
        ...snippetOf(section.contentMarkdown, start, end),
        match: 'exact',
      });
      count += 1;
      if (count >= MAX_HITS_PER_SECTION || hits.length >= MAX_HITS) break;
    }
    if (hits.length >= MAX_HITS) break;
  }
  return hits;
}

/**
 * Where the query's words stand in `text` (a server passage's snippet): each word on its own, from the
 * start of a word, its last letters free (the server matched every inflected form: "služeb" marks
 * "služby").
 */
function wordRanges(text: string, query: string): Range[] {
  // A word of four letters or fewer is marked whole ("for" is not "format"); a longer one by its
  // stem, whatever ending follows.
  const alternatives = fold(query)
    .split(/[^\p{L}\p{N}]+/u)
    .filter((word) => word.length >= MIN_QUERY_LENGTH)
    .map((word) =>
      word.length > 4
        ? `${escapeRegExp(word.slice(0, Math.max(4, word.length - 2)))}[\\p{L}\\p{N}]*`
        : `${escapeRegExp(word)}(?![\\p{L}\\p{N}])`,
    );
  if (alternatives.length === 0) return [];
  const pattern = new RegExp(`(?<![\\p{L}\\p{N}])(?:${alternatives.join('|')})`, 'gu');
  const map = foldWithMap(text);
  const ranges: Range[] = [];
  for (const match of map.text.matchAll(pattern)) {
    ranges.push([map.source[match.index]!, map.source[match.index + match[0].length]!]);
  }
  return ranges;
}

/**
 * `text` as letters and digits only (folded), for comparing a passage's Markdown with the plain text
 * the server cut its snippet from: link and image targets and citation markers go first (the plain
 * text has none), then everything that is neither a letter nor a digit (markup, spaces), so that
 * "`Promise`s" and "Promises" compare equal.
 */
function bare(text: string): string {
  return fold(text)
    .replace(/\]\([^)]*\)/g, ']')
    .replace(/\[(?:kb_|web_|fig:|\d)[^\]]*\]/g, '')
    .replace(/[^\p{L}\p{N}]+/gu, '');
}

/** How much of a snippet's start must be found in its passage. */
const SNIPPET_CHECK_CHARS = 40;

/**
 * The server's passages (#292) as hits of the list. `passage` is the passage's Markdown as the
 * outline loaded here has it (what the editor looks for when the hit is opened). A passage of a
 * section the outline does not have (any more), or whose text there is not the one the server cut
 * its snippet from (the two saw different versions of the section), is left out.
 */
export function passageHits(
  results: readonly BookSearchResult[],
  sections: readonly SearchableSection[],
  query: string,
): BookHit[] {
  const byId = new Map(sections.map((section) => [section.id, section]));
  return results.flatMap((result) => {
    const section = byId.get(result.nodeId);
    if (!section) return [];
    const passage = section.contentMarkdown.slice(result.start, result.end);
    // The snippet's start, without its last word (it may be cut short), must be the passage's text.
    const head = bare(result.snippet.replace(/\s*\S*$/, '')).slice(0, SNIPPET_CHECK_CHARS);
    if (head && !bare(passage).includes(head)) return [];
    return [
      {
        nodeId: result.nodeId,
        sectionNumber: section.sectionNumber,
        title: section.title,
        start: result.start,
        end: result.end,
        snippet: result.snippet,
        snippetRanges:
          result.match === 'meaning' || result.match === 'weak'
            ? []
            : wordRanges(result.snippet, query),
        match: result.match,
        passage,
      },
    ];
  });
}

/**
 * Where a passage found by the server is in `text`, a section's text as the editor has it now: in
 * place, else its occurrence nearest to `start`; `null` when it is gone (edited since).
 */
export function locatePassage(
  text: string,
  passage: string,
  start: number,
): readonly [number, number] | null {
  if (!passage) return null;
  if (text.startsWith(passage, start)) return [start, start + passage.length];
  let best: number | null = null;
  for (let at = text.indexOf(passage); at >= 0; at = text.indexOf(passage, at + 1)) {
    if (best === null || Math.abs(at - start) < Math.abs(best - start)) best = at;
  }
  return best === null ? null : [best, best + passage.length];
}

/**
 * The exact hits, then passages found otherwise (by meaning, #292) in their own order, leaving out a
 * passage that holds one of the exact hits of its section: the list shows that one already, with a
 * sharper range. The server's weak matches (the closest passages when it found nothing) only with
 * `weak` and only where the list would otherwise be empty.
 */
export function mergeHits(
  exact: readonly BookHit[],
  others: readonly BookHit[],
  { weak = false }: { weak?: boolean } = {},
): BookHit[] {
  const kept = others.filter(
    (other) =>
      other.match !== 'weak' &&
      !exact.some(
        (hit) => hit.nodeId === other.nodeId && hit.start >= other.start && hit.start < other.end,
      ),
  );
  const merged = [...exact, ...kept];
  return merged.length || !weak ? merged : others.filter((other) => other.match === 'weak');
}

/**
 * Where the hit `[start, end)` of `query` is in `text`, a section's text as the editor has it now:
 * the same place when it still holds the words there, else the occurrence nearest to it (the draft
 * may have moved on since the outline was loaded, or have its line ends normalised); `null` when the
 * words are gone.
 */
export function locateHit(
  text: string,
  query: string,
  start: number,
  end: number,
): readonly [number, number] | null {
  const pattern = queryPattern(query);
  if (!pattern) return null;
  let best: [number, number] | null = null;
  const map = foldWithMap(text);
  for (let match = pattern.exec(map.text); match; match = pattern.exec(map.text)) {
    const from = map.source[match.index]!;
    const to = map.source[match.index + match[0].length]!;
    if (!best || Math.abs(from - start) < Math.abs(best[0] - start)) best = [from, to];
    if (from === start && to === end) break;
  }
  return best;
}
