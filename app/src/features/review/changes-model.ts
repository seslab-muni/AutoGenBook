import type { ReviewRound } from '@/api/types';

/** A run of the round's text: unchanged, removed by the revision, added by it, or an issue's mark. */
export type ChangePiece =
  | { kind: 'same'; text: string }
  | { kind: 'removed'; text: string }
  | { kind: 'added'; text: string }
  | { kind: 'marker'; number: number; outcome: ReviewRound['issues'][number]['outcome'] };

/** Code points, as the API counts offsets (a UTF-16 string has two units per astral character). */
function codePoints(text: string): string[] {
  return Array.from(text);
}

/**
 * The round as one text: `before` with each hunk's removed words and the added ones in their place,
 * and each issue's number where the revision addressed it - right after the edit that touches its
 * quote, else at the end of the quote (an issue the revision did not touch). Issues on the whole
 * section have no place in the text.
 */
export function changePieces(round: ReviewRound): ChangePiece[] {
  const before = codePoints(round.before);
  const hunks = [...round.hunks].sort((a, b) => a.start - b.start);
  // An issue an edit touched gets its number right after the last edit inside its quote (an
  // insertion anywhere in it counts); one no edit touched, at the end of its quote.
  const afterHunk = new Map<number, ReviewRound['issues']>();
  const atOffset = new Map<number, ReviewRound['issues']>();
  for (const issue of round.issues) {
    if (issue.start == null || issue.end == null) continue;
    const start = issue.start;
    const end = issue.end;
    let last = -1;
    hunks.forEach((h, index) => {
      const inside =
        h.start === h.end ? h.start >= start && h.start <= end : h.start < end && h.end > start;
      if (inside) last = index;
    });
    const [map, key] = last >= 0 ? [afterHunk, last] : [atOffset, end];
    map.set(key, [...(map.get(key) ?? []), issue]);
  }
  const pieces: ChangePiece[] = [];
  const push = (issues: ReviewRound['issues'] | undefined) => {
    for (const issue of issues ?? [])
      pieces.push({ kind: 'marker', number: issue.number, outcome: issue.outcome });
  };
  // Unchanged text from `from` to `to`, with the numbers of untouched quotes ending inside it (and
  // at `to` itself, before what follows).
  const same = (from: number, to: number) => {
    let pos = from;
    for (const at of [...atOffset.keys()]
      .filter((k) => k >= from && k <= to)
      .sort((a, b) => a - b)) {
      if (at > pos) pieces.push({ kind: 'same', text: before.slice(pos, at).join('') });
      push(atOffset.get(at));
      atOffset.delete(at);
      pos = at;
    }
    if (to > pos) pieces.push({ kind: 'same', text: before.slice(pos, to).join('') });
  };
  let pos = 0;
  hunks.forEach((hunk, index) => {
    same(pos, hunk.start);
    if (hunk.removed) pieces.push({ kind: 'removed', text: hunk.removed });
    if (hunk.added) pieces.push({ kind: 'added', text: hunk.added });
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
  const fixed = round.issues.filter((issue) => issue.outcome === 'fixed').length;
  return { raised: round.issues.length, fixed, open: round.issues.length - fixed };
}
