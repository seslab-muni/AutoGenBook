/**
 * Text matching shared by every search box of the app: case- and diacritic-insensitive ("uvod"
 * finds "Úvod"), with the matched ranges in the original text for highlighting. `fuzzyMatch` is for
 * names (titles, commands, projects): the query's characters in order, each next to the one before
 * or starting a word;
 * `findAll` is for body text: whole words and phrases, never scattered characters.
 */

const MARKS = /\p{M}/gu;

/** A text folded for matching, and for each of its code units the index in the original text. */
export interface Folded {
  text: string;
  /** `source[i]` is where folded code unit `i` came from; `source[text.length]` is the end. */
  source: number[];
}

function foldPart(part: string): string {
  return part.normalize('NFD').replace(MARKS, '').toLowerCase();
}

/** `text` in lower case and without accents (`Příliš` -> `prilis`). */
export function fold(text: string): string {
  return foldPart(text);
}

/** `fold(text)` with the way back to the original text's positions. */
export function foldWithMap(text: string): Folded {
  let folded = '';
  const source: number[] = [];
  let index = 0;
  for (const char of text) {
    const part = foldPart(char);
    for (let k = 0; k < part.length; k += 1) source.push(index);
    folded += part;
    index += char.length;
  }
  source.push(index);
  return { text: folded, source };
}

/** A matched range of the original text, `[start, end)`. */
export type Range = readonly [number, number];

export interface FuzzyMatch {
  /** Higher is better; only comparable between matches of the same query. */
  score: number;
  ranges: Range[];
}

function isWordStart(text: string, index: number): boolean {
  if (index === 0) return true;
  const before = text[index - 1]!;
  return !/[\p{L}\p{N}]/u.test(before) || (/\p{Ll}/u.test(before) && /\p{Lu}/u.test(text[index]!));
}

function toRanges(folded: Folded, positions: readonly number[]): Range[] {
  const ranges: [number, number][] = [];
  for (const position of positions) {
    const start = folded.source[position]!;
    const end = folded.source[position + 1]!;
    const last = ranges.at(-1);
    if (last && last[1] === start) last[1] = end;
    else if (!last || last[1] < end) ranges.push([start, end]);
  }
  return ranges;
}

/** One query word against the folded text: a substring first, else its characters in order. */
function matchWord(word: string, folded: Folded): { score: number; positions: number[] } | null {
  const text = folded.text;
  const at = text.indexOf(word);
  if (at >= 0) {
    // A word start is better than the middle of a word, the start of the text best of all.
    let best = at;
    for (let i = at; i >= 0; i = text.indexOf(word, i + 1)) {
      if (isWordStart(text, i)) {
        best = i;
        break;
      }
    }
    const positions = Array.from({ length: word.length }, (_, k) => best + k);
    const bonus = best === 0 ? 3 : isWordStart(text, best) ? 2 : 0;
    return { score: word.length * 4 + bonus * word.length - best / 100, positions };
  }
  // Characters in order, each right after the one before or at the start of a word ("hop" finds
  // "Hide outline pane"): scattered letters inside words would match almost anything.
  const positions: number[] = [];
  let score = 0;
  for (const char of word) {
    const previous = positions.at(-1);
    let found = -1;
    if (previous !== undefined && text[previous + 1] === char) found = previous + 1;
    else {
      for (let i = previous === undefined ? 0 : previous + 1; i < text.length; i += 1) {
        if (text[i] === char && isWordStart(text, i)) {
          found = i;
          break;
        }
      }
    }
    if (found < 0) return null;
    score += previous !== undefined && found === previous + 1 ? 3 : 2;
    positions.push(found);
  }
  return { score: score - (positions.at(-1)! - positions[0]!) / 50, positions };
}

/**
 * Whether every word of `query` is in `text`, each as a substring or as its characters in order;
 * `null` when not. An empty query matches everything with score 0.
 */
export function fuzzyMatch(query: string, text: string): FuzzyMatch | null {
  const words = fold(query).split(/\s+/).filter(Boolean);
  if (words.length === 0) return { score: 0, ranges: [] };
  const folded = foldWithMap(text);
  let score = 0;
  const positions: number[] = [];
  for (const word of words) {
    const match = matchWord(word, folded);
    if (!match) return null;
    score += match.score;
    positions.push(...match.positions);
  }
  positions.sort((a, b) => a - b);
  return { score, ranges: toRanges(folded, positions) };
}

/** Whether `text` contains `query` (case- and diacritic-insensitive), e.g. for a filter box. */
export function includesFolded(text: string, query: string): boolean {
  return fold(text).includes(fold(query.trim()));
}

/** The first place `text` contains `query` (folded), as a range of `text`; `null` when it does not. */
export function findFolded(text: string, query: string): Range | null {
  const needle = fold(query.trim());
  if (!needle) return null;
  const folded = foldWithMap(text);
  const at = folded.text.indexOf(needle);
  if (at < 0) return null;
  return [folded.source[at]!, folded.source[at + needle.length]!];
}
