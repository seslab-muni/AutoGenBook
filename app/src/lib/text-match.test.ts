import { describe, expect, it } from 'vitest';

import { findFolded, fold, foldWithMap, fuzzyMatch, includesFolded } from './text-match';

describe('text matching', () => {
  it('folds case and accents', () => {
    expect(fold('Příliš žluťoučký kůň ÚPĚL')).toBe('prilis zlutoucky kun upel');
    expect(includesFolded('Úvod do teorie', 'uvod')).toBe(true);
    expect(findFolded('Kapitola: Úvod', 'UVOD')).toEqual([10, 14]);
  });

  it('keeps the way back to the original positions', () => {
    const folded = foldWithMap('áb'); // a + combining acute, b
    expect(folded.text).toBe('ab');
    expect(folded.source).toEqual([0, 2, 3]);
  });

  it('finds names by their characters in order, best where they start words', () => {
    expect(fuzzyMatch('uvod', 'Úvod')?.ranges).toEqual([[0, 4]]);
    expect(fuzzyMatch('hop', 'Hide outline pane')?.ranges).toEqual([
      [0, 1],
      [5, 6],
      [13, 14],
    ]);
    expect(fuzzyMatch('xyz', 'Hide outline pane')).toBeNull();
    // Every word must match.
    expect(fuzzyMatch('outline pane', 'Hide outline pane')).not.toBeNull();
    expect(fuzzyMatch('outline zzz', 'Hide outline pane')).toBeNull();
    const start = fuzzyMatch('out', 'Outline: Undo')!;
    const middle = fuzzyMatch('out', 'Layout things')!;
    expect(start.score).toBeGreaterThan(middle.score);
  });

  it('matches everything with no query', () => {
    expect(fuzzyMatch('  ', 'anything')).toEqual({ score: 0, ranges: [] });
  });
});

describe('scattered letters', () => {
  it('do not match inside words', () => {
    expect(fuzzyMatch('undo', 'Add sub-section')).toBeNull();
    expect(fuzzyMatch('dk', 'Dark')).toBeNull();
  });
});
