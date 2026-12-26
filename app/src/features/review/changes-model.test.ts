import { describe, expect, it } from 'vitest';

import type { ReviewRound } from '@/api/types';

import { changePieces, outcomeCounts, wordCounts } from './changes-model';

function issue(
  number: number,
  outcome: 'fixed' | 'open' | 'unchecked',
  start: number | null,
  end: number | null,
): ReviewRound['issues'][number] {
  return {
    number,
    type: 'coverage',
    severity: 'major',
    description: `Issue ${number}.`,
    requiredFix: '',
    quote: '',
    start,
    end,
    outcome,
    note: '',
    openStart: null,
    openEnd: null,
    commentId: null,
    commentStatus: null,
  };
}

const before = 'The date 1820 is wrong. Some filler here. A closing line.';
const round: ReviewRound = {
  round: 1,
  runId: null,
  summary: '',
  before,
  after: 'The date is unknown. A closing line.',
  // "1820 is wrong" -> "is unknown"; "Some filler here. " removed.
  hunks: [
    { start: 9, end: 22, removed: '1820 is wrong', added: 'is unknown' },
    { start: 24, end: 42, removed: 'Some filler here. ', added: '' },
  ],
  issues: [
    issue(1, 'fixed', 9, 13),
    issue(2, 'fixed', 24, 41),
    issue(3, 'open', 42, 56),
    issue(4, 'unchecked', null, null),
  ],
  newIssues: [],
  kept: true,
};

describe('the Changes view model (issue #310)', () => {
  it('puts the edits in place and each number after what addressed it', () => {
    expect(changePieces(round)).toEqual([
      { kind: 'same', text: 'The date ', issues: [] },
      { kind: 'removed', text: '1820 is wrong', issues: [1] },
      { kind: 'added', text: 'is unknown', issues: [1] },
      { kind: 'marker', number: 1, outcome: 'fixed' },
      { kind: 'same', text: '. ', issues: [] },
      { kind: 'removed', text: 'Some filler here. ', issues: [2] },
      { kind: 'marker', number: 2, outcome: 'fixed' },
      // Untouched by the revision: its change is its quote.
      { kind: 'same', text: 'A closing line', issues: [3] },
      { kind: 'marker', number: 3, outcome: 'open' },
      { kind: 'same', text: '.', issues: [] },
    ]);
  });

  it('puts a number after an insertion inside its quote, and after the last edit of a long quote', () => {
    const text = 'One two three four.';
    const pieces = changePieces({
      ...round,
      before: text,
      hunks: [
        { start: 4, end: 4, removed: '', added: 'and ' },
        { start: 14, end: 18, removed: 'four', added: 'five' },
      ],
      issues: [issue(1, 'fixed', 0, 7), issue(2, 'open', 0, 18)],
    });
    expect(pieces).toEqual([
      { kind: 'same', text: 'One ', issues: [] },
      // Both quotes hold the insertion; only the long one the replacement.
      { kind: 'added', text: 'and ', issues: [1, 2] },
      { kind: 'marker', number: 1, outcome: 'fixed' },
      { kind: 'same', text: 'two three ', issues: [] },
      { kind: 'removed', text: 'four', issues: [2] },
      { kind: 'added', text: 'five', issues: [2] },
      { kind: 'marker', number: 2, outcome: 'open' },
      { kind: 'same', text: '.', issues: [] },
    ]);
  });

  it('counts code points, as the API does', () => {
    const astral = 'Let \u{1d4ae} be a set. Old word.';
    const at = Array.from(astral).join('').indexOf('Old');
    const cp = Array.from(astral.slice(0, at)).length;
    const pieces = changePieces({
      ...round,
      before: astral,
      hunks: [{ start: cp, end: cp + 3, removed: 'Old', added: 'New' }],
      issues: [issue(1, 'fixed', cp, cp + 3)],
    });
    expect(pieces[0]).toEqual({ kind: 'same', text: 'Let \u{1d4ae} be a set. ', issues: [] });
    expect(pieces.at(-1)).toEqual({ kind: 'same', text: ' word.', issues: [] });
  });

  it('marks an untouched quote inside unchanged text, overlapping quotes run by run', () => {
    const text = 'Alpha beta gamma delta.';
    const pieces = changePieces({
      ...round,
      before: text,
      hunks: [],
      issues: [issue(1, 'open', 6, 16), issue(2, 'open', 11, 22), issue(3, 'open', null, null)],
    });
    expect(pieces).toEqual([
      { kind: 'same', text: 'Alpha ', issues: [] },
      { kind: 'same', text: 'beta ', issues: [1] },
      { kind: 'same', text: 'gamma', issues: [1, 2] },
      { kind: 'marker', number: 1, outcome: 'open' },
      { kind: 'same', text: ' delta', issues: [2] },
      { kind: 'marker', number: 2, outcome: 'open' },
      { kind: 'same', text: '.', issues: [] },
    ]);
  });

  it('counts words and outcomes; an issue without a verdict stays open', () => {
    expect(wordCounts(round)).toEqual({ added: 2, removed: 6 });
    expect(outcomeCounts(round)).toEqual({ raised: 4, fixed: 2, open: 2 });
  });

  it('counts a repaired citation as resolved (A2b)', () => {
    const repaired = {
      ...round,
      issues: round.issues.map((issue, i) =>
        i === 0
          ? { ...issue, outcome: 'recited' as const }
          : i === 1
            ? { ...issue, outcome: 'rewritten' as const }
            : issue,
      ),
    };
    expect(outcomeCounts(repaired).fixed).toBe(
      outcomeCounts(round).fixed +
        [round.issues[0], round.issues[1]].filter((issue) => issue?.outcome !== 'fixed').length,
    );
  });
});
