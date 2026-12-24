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
  // Where each issue's number goes, in `before` offsets; after a hunk ending there, if one does.
  const markers = new Map<number, ReviewRound['issues']>();
  for (const issue of round.issues) {
    if (issue.start == null || issue.end == null) continue;
    const start = issue.start;
    const end = issue.end;
    // An edit inside the quote (an insertion anywhere in it, from its start to its end).
    const touched = hunks.find((h) =>
      h.start === h.end ? h.start >= start && h.start <= end : h.start < end && h.end > start,
    );
    const at = touched ? touched.end : end;
    markers.set(at, [...(markers.get(at) ?? []), issue]);
  }
  const pieces: ChangePiece[] = [];
  const same = (from: number, to: number) => {
    let pos = from;
    for (const at of [...markers.keys()].filter((k) => k > from && k < to).sort((a, b) => a - b)) {
      if (at > pos) pieces.push({ kind: 'same', text: before.slice(pos, at).join('') });
      pushMarkers(at);
      pos = at;
    }
    if (to > pos) pieces.push({ kind: 'same', text: before.slice(pos, to).join('') });
  };
  const pushMarkers = (at: number) => {
    for (const issue of markers.get(at) ?? [])
      pieces.push({ kind: 'marker', number: issue.number, outcome: issue.outcome });
    markers.delete(at);
  };
  let pos = 0;
  pushMarkers(0);
  for (const hunk of hunks) {
    same(pos, hunk.start);
    if (hunk.start > pos) pushMarkers(hunk.start);
    if (hunk.removed) pieces.push({ kind: 'removed', text: hunk.removed });
    if (hunk.added) pieces.push({ kind: 'added', text: hunk.added });
    pushMarkers(hunk.end);
    pos = hunk.end;
  }
  same(pos, before.length);
  for (const at of [...markers.keys()].sort((a, b) => a - b)) pushMarkers(at);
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
