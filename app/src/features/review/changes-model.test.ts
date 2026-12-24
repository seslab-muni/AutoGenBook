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
};

describe('the Changes view model (issue #310)', () => {
  it('puts the edits in place and each number after what addressed it', () => {
    expect(changePieces(round)).toEqual([
      { kind: 'same', text: 'The date ' },
      { kind: 'removed', text: '1820 is wrong' },
      { kind: 'added', text: 'is unknown' },
      { kind: 'marker', number: 1, outcome: 'fixed' },
      { kind: 'same', text: '. ' },
      { kind: 'removed', text: 'Some filler here. ' },
      { kind: 'marker', number: 2, outcome: 'fixed' },
      { kind: 'same', text: 'A closing line' },
      { kind: 'marker', number: 3, outcome: 'open' },
      { kind: 'same', text: '.' },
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
    expect(pieces[0]).toEqual({ kind: 'same', text: 'Let \u{1d4ae} be a set. ' });
    expect(pieces.at(-1)).toEqual({ kind: 'same', text: ' word.' });
  });

  it('counts words and outcomes; an issue without a verdict stays open', () => {
    expect(wordCounts(round)).toEqual({ added: 2, removed: 6 });
    expect(outcomeCounts(round)).toEqual({ raised: 4, fixed: 2, open: 2 });
  });
});
