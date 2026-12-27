import { describe, expect, it } from 'vitest';

import type { PlacedFigure } from '@/api/types';

import { altTextGap, altTextWarning } from './alt-text-gap';

let next = 0;
function figure(
  section: string,
  altState: PlacedFigure['altState'],
  extra: Partial<PlacedFigure> = {},
): PlacedFigure {
  next += 1;
  return {
    key: `fig_${next}`,
    figureId: `id-${next}`,
    sourceId: 'source',
    nodeId: `node-${section}`,
    sectionNumber: section,
    sectionTitle: `Title ${section}`,
    caption: 'A caption',
    sentence: '',
    isTable: false,
    altText: null,
    altState,
    altDrafted: false,
    altAt: null,
    ...extra,
  };
}

function words(items: PlacedFigure[]) {
  const gap = altTextGap(items);
  return gap ? altTextWarning(gap) : null;
}

describe('the alt-text warning (issue #480)', () => {
  it('is null when every picture is confirmed, and ignores rebuilt tables', () => {
    expect(altTextGap([])).toBeNull();
    expect(
      altTextGap([figure('1.1', 'confirmed'), figure('1.2', 'none', { isTable: true })]),
    ).toBeNull();
  });

  it('counts drafts and figures without any alt text, each section once, in book order', () => {
    const items = [
      figure('1.1', 'confirmed'),
      figure('1.2', 'drafted'),
      figure('2.1', 'none'),
      figure('1.2', 'none'),
    ];
    const gap = altTextGap(items)!;
    expect(gap.figures).toBe(3);
    expect(gap.sections.map((s) => s.number)).toEqual(['1.2', '2.1']);
    expect(gap.firstKey).toBe(items[1]!.key);
  });

  it('says one figure in one section', () => {
    expect(words([figure('2.2', 'drafted')])).toEqual({
      shown:
        'Alt text not confirmed in section 2.2 (1 figure). This figure is exported with its caption as the alternative text.',
      full: 'Alt text not confirmed in section 2.2 “Title 2.2” (1 figure). This figure is exported with its caption as the alternative text.',
    });
  });

  it('says several figures in one section', () => {
    expect(words([figure('2.2', 'drafted'), figure('2.2', 'none')])?.shown).toBe(
      'Alt text not confirmed in section 2.2 (2 figures). These figures are exported with their captions as the alternative text.',
    );
  });

  it('lists two sections with "and" and more with commas', () => {
    expect(words([figure('1.2', 'none'), figure('2.1', 'none')])?.shown).toBe(
      'Alt text not confirmed in sections 1.2 and 2.1 (2 figures). These figures are exported with their captions as the alternative text.',
    );
    const three = words([
      figure('1.2', 'none'),
      figure('2.1', 'drafted'),
      figure('3.4', 'none'),
      figure('3.4', 'none'),
      figure('3.4', 'drafted'),
    ]);
    expect(three?.shown).toBe(
      'Alt text not confirmed in sections 1.2, 2.1 and 3.4 (5 figures). These figures are exported with their captions as the alternative text.',
    );
    expect(three?.full).toContain('sections 1.2 “Title 1.2”, 2.1 “Title 2.1” and 3.4 “Title 3.4”');
  });

  it('shows six sections in full, and of more the first five and how many more', () => {
    const six = ['1', '2', '3', '4', '5', '6'].map((n) => figure(n, 'none'));
    expect(words(six)?.shown).toContain('sections 1, 2, 3, 4, 5 and 6 (6 figures)');
    const nine = ['1', '2', '3', '4', '5', '6', '7', '8', '9'].map((n) => figure(n, 'none'));
    const nineWords = words(nine)!;
    expect(nineWords.shown).toContain('sections 1, 2, 3, 4, 5 and 4 more (9 figures)');
    // The full list (the tooltip, a screen reader) names every one with its title.
    expect(nineWords.full).toContain('8 “Title 8” and 9 “Title 9” (9 figures)');
  });
});
