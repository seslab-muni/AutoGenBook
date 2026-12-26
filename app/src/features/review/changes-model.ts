import type { ReviewRound } from '@/api/types';

/**
 * A run of the round's text - unchanged, removed by the revision or added by it - with the issues
 * whose change it is (`issues`: their numbers), or an issue's mark.
 */
export type ChangePiece =
  | { kind: 'same' | 'removed' | 'added'; text: string; issues: readonly number[] }
  | { kind: 'marker'; number: number; outcome: ReviewRound['issues'][number]['outcome'] };

/** Code points, as the API counts offsets (a UTF-16 string has two units per astral character). */
function codePoints(text: string): string[] {
  return Array.from(text);
}

type Hunk = ReviewRound['hunks'][number];

/** Whether an edit is inside a quote: a replacement overlapping it, an insertion anywhere in it. */
function touches(hunk: Hunk, start: number, end: number): boolean {
  return hunk.start === hunk.end
    ? hunk.start >= start && hunk.start <= end
    : hunk.start < end && hunk.end > start;
}

/**
 * The round as one text: `before` with each hunk's removed words and the added ones in their place,
 * and each issue's number where the revision addressed it - right after the last edit that touches
 * its quote, else at the end of the quote (an issue the revision did not touch). An issue's change
 * is the edits inside its quote, or the quote itself where none is; issues on the whole section have
 * no place in the text.
 */
export function changePieces(round: ReviewRound): ChangePiece[] {
  const before = codePoints(round.before);
  const hunks = [...round.hunks].sort((a, b) => a.start - b.start);
  // The numbers of the issues each edit belongs to; the quotes no edit touched; where numbers go.
  const ofHunk = hunks.map((): number[] => []);
  const untouched: { number: number; start: number; end: number }[] = [];
  const afterHunk = new Map<number, ReviewRound['issues']>();
  const atOffset = new Map<number, ReviewRound['issues']>();
  for (const issue of round.issues) {
    if (issue.start == null || issue.end == null) continue;
    const { start, end } = issue;
    let last = -1;
    hunks.forEach((h, index) => {
      if (!touches(h, start, end)) return;
      ofHunk[index]!.push(issue.number);
      last = index;
    });
    if (last < 0) untouched.push({ number: issue.number, start, end });
    const [map, key] = last >= 0 ? [afterHunk, last] : [atOffset, end];
    map.set(key, [...(map.get(key) ?? []), issue]);
  }
  const pieces: ChangePiece[] = [];
  const push = (issues: ReviewRound['issues'] | undefined) => {
    for (const issue of issues ?? [])
      pieces.push({ kind: 'marker', number: issue.number, outcome: issue.outcome });
  };
  // Unchanged text from `from` to `to`, cut where an untouched quote starts or ends (its number
  // goes there, before what follows), each run carrying the quotes it is part of.
  const same = (from: number, to: number) => {
    const cuts = new Set([...atOffset.keys(), ...untouched.map((q) => q.start)]);
    let pos = from;
    const run = (end: number) => {
      if (end <= pos) return;
      const issues = untouched.filter((q) => q.start <= pos && end <= q.end).map((q) => q.number);
      pieces.push({ kind: 'same', text: before.slice(pos, end).join(''), issues });
      pos = end;
    };
    for (const at of [...cuts].filter((k) => k >= from && k <= to).sort((a, b) => a - b)) {
      run(at);
      push(atOffset.get(at));
      atOffset.delete(at);
    }
    run(to);
  };
  let pos = 0;
  hunks.forEach((hunk, index) => {
    same(pos, hunk.start);
    const issues = ofHunk[index]!;
    if (hunk.removed) pieces.push({ kind: 'removed', text: hunk.removed, issues });
    if (hunk.added) pieces.push({ kind: 'added', text: hunk.added, issues });
    push(afterHunk.get(index));
    pos = hunk.end;
  });
  same(pos, before.length);
  // Offsets past the text (should not happen): at the end rather than lost.
  for (const at of [...atOffset.keys()].sort((a, b) => a - b)) push(atOffset.get(at));
  return pieces;
}

function words(text: string): number {
  return text.split(/\s+/).filter(Boolean).length;
}

/** Words the round added and removed. */
export function wordCounts(round: ReviewRound): { added: number; removed: number } {
  let added = 0;
  let removed = 0;
  for (const hunk of round.hunks) {
    added += words(hunk.added);
    removed += words(hunk.removed);
  }
  return { added, removed };
}

/** The round's issues by outcome: an issue without a verdict stays open, as the engine keeps it. */
export function outcomeCounts(round: ReviewRound): { raised: number; fixed: number; open: number } {
  // A repaired citation (A2b: re-cited or rewritten to its source) is resolved, as a fix is.
  const fixed = round.issues.filter((issue) =>
    ['fixed', 'recited', 'rewritten'].includes(issue.outcome),
  ).length;
  return { raised: round.issues.length, fixed, open: round.issues.length - fixed };
}
