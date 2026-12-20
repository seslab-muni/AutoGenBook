import { describe, expect, it } from 'vitest';

import type { OutlineNode } from '@/api/types';

import { numberFigures, placementsOf } from './figure-numbers';
import {
  cleanCaption,
  detectLanguage,
  documentLanguage,
  figrefLabel,
  figureReferenceAt,
  figureWords,
  findFigureReferences,
  lonePlacement,
  parseFigrefLabel,
  placementSource,
  printedCaption,
  referenceText,
  startsSentence,
} from './figures';

function node(id: string, parentId: string | null, orderIndex: number, text = ''): OutlineNode {
  return {
    id,
    parentId,
    orderIndex,
    title: id,
    summary: '',
    level: parentId ? 2 : 1,
    sectionNumber: '',
    status: 'final',
    targetPages: 1,
    wordBudget: 100,
    actualWords: 0,
    equationDensityLevel: 0,
    mathLevel: 'none',
    contentMarkdown: text,
    contentLatex: '',
    structureLocked: false,
    contentLocked: false,
    sourceScope: 'inherit',
    sourceIds: [],
    createdAt: '',
    updatedAt: '',
  } as unknown as OutlineNode;
}

describe('numberFigures', () => {
  const flat = [
    // Out of order on purpose: numbering follows the outline, not the list.
    node('ch2', null, 1),
    node('ch1', null, 0),
    node('s1', 'ch1', 0, '![A](fig:a)\n\nText.\n\n![B](fig:b)'),
    node('s2', 'ch1', 1, '![A again](fig:a)\n\n![Gone](fig:gone)'),
    node('s3', 'ch2', 0, 'See [fig:c].\n\n![C](fig:c)'),
  ];
  const known = new Set(['a', 'b', 'c']);

  it('numbers per chapter in document order, once per figure, skipping unprintable ones', () => {
    const { numbers, placedIn } = numberFigures(
      flat,
      (item) => item.contentMarkdown,
      (key) => known.has(key),
    );
    expect(Object.fromEntries(numbers)).toEqual({ a: '1.1', b: '1.2', c: '2.1' });
    // The first placement is the printed one.
    expect(placedIn.get('a')).toBe('s1');
  });

  it('numbers rebuilt tables on their own, as the engine prints them', () => {
    const { numbers } = numberFigures(
      flat,
      (item) => item.contentMarkdown,
      (key) => known.has(key),
      (key) => key === 'b',
    );
    expect(Object.fromEntries(numbers)).toEqual({ a: '1.1', b: '1.1', c: '2.1' });
  });

  it('reads the open section from the draft', () => {
    const { numbers } = numberFigures(
      flat,
      (item) => (item.id === 's1' ? '![B](fig:b)' : item.contentMarkdown),
      (key) => known.has(key),
    );
    expect(Object.fromEntries(numbers)).toEqual({ b: '1.1', a: '1.2', c: '2.1' });
  });

  it('finds placements as the engine numbers them, wherever they sit', () => {
    // `FigureRenderer.number_sections` matches every `![..](fig:<key>)` in the raw text (#229 review).
    expect(
      placementsOf(
        'Text\n![In a line](fig:a)\n\n- ![Listed](fig:b)\n\n> ![Quoted](fig:d)\n\n![Own](fig:c)\n',
      ),
    ).toEqual([
      { key: 'a', caption: 'In a line' },
      { key: 'b', caption: 'Listed' },
      { key: 'd', caption: 'Quoted' },
      { key: 'c', caption: 'Own' },
    ]);
    // Forms the engine does not recognise are not placements.
    expect(placementsOf('![x](fig:b "t")\n\n![x](<fig:c>)\n')).toEqual([]);
  });
});

describe('figure markers', () => {
  it('finds references, not images or links', () => {
    const text = '[fig:a] and ![x](fig:b) and [fig:c](http://x) and word[fig:d] (see [fig:e])';
    expect(findFigureReferences(text).map((ref) => ref.key)).toEqual(['a', 'e']);
  });

  it('recognises a lone placement', () => {
    expect(lonePlacement('![Caption [@k]](fig:fig_s_page_3_1)')).toEqual({
      caption: 'Caption [@k]',
      key: 'fig_s_page_3_1',
    });
    expect(lonePlacement('Text ![x](fig:a)')).toBeNull();
  });

  it('cleans captions as the engine does', () => {
    expect(cleanCaption('  A [kb_x_page_1_1]\nchart ')).toBe('A chart');
    expect(cleanCaption('**Growth of services**')).toBe('Growth of services');
    expect(cleanCaption('Odd ] bracket , here')).toBe('Odd bracket, here');
    const long = cleanCaption(`${'word '.repeat(60)}end`);
    expect(long.length).toBeLessThanOrEqual(201);
    expect(long.endsWith('word…')).toBe(true);
    expect(placementSource('k', 'Cap [x]')).toBe('![Cap](fig:k)');
  });

  it('prints the written caption, else the figure own, else its label, with one full stop', () => {
    expect(printedCaption('Written...', 'Own', 'Fig. 1')).toBe('Written.');
    expect(printedCaption('', 'Own [k]', 'Fig. 1')).toBe('Own.');
    expect(printedCaption('[only a key]', '', 'Fig. 1')).toBe('Fig. 1.');
    expect(printedCaption('', '', '')).toBe('');
  });

  it('knows where a sentence starts', () => {
    expect(startsSentence('')).toBe(true);
    expect(startsSentence('Done. ')).toBe(true);
    expect(startsSentence('Para.\n\n')).toBe(true);
    expect(startsSentence('as shown in ')).toBe(false);
  });

  it('finds a reference at an offset only where it is one', () => {
    expect(figureReferenceAt('see [fig:a]', 4)).toBe(true);
    expect(figureReferenceAt('see ![fig:a]', 5)).toBe(false);
    expect(figureReferenceAt('[fig:a]', 0)).toBe(true);
  });

  it('round-trips the reference atom label', () => {
    expect(parseFigrefLabel(figrefLabel('k', true))).toEqual({
      key: 'k',
      sentenceStart: true,
      form: 'keep',
    });
    expect(parseFigrefLabel(figrefLabel('k', false))).toEqual({
      key: 'k',
      sentenceStart: false,
      form: 'keep',
    });
    expect(parseFigrefLabel(figrefLabel('k', true, 'paren'))).toEqual({
      key: 'k',
      sentenceStart: true,
      form: 'paren',
    });
    expect(parseFigrefLabel(figrefLabel('k', false, 'drop'))).toEqual({
      key: 'k',
      sentenceStart: false,
      form: 'drop',
    });
  });
});

describe('language', () => {
  it('labels per language, capitalising at a sentence start', () => {
    expect(figureWords('cs')).toEqual({
      label: 'Obrázek',
      reference: 'obr.',
      source: 'Zdroj:',
      tableLabel: 'Tabulka',
      tableReference: 'tab.',
    });
    expect(figureWords('xx').label).toBe('Figure');
    expect(referenceText(figureWords('cs'), '3.2', false)).toBe('obr.\u00a03.2');
    expect(referenceText(figureWords('cs'), '3.2', true)).toBe('Obr.\u00a03.2');
    expect(referenceText(figureWords('en'), '3.2', false)).toBe('Fig.\u00a03.2');
    expect(referenceText(figureWords('cs'), '1.1', true, true)).toBe('Tab.\u00a01.1');
  });

  it('detects the language of a spec', () => {
    expect(detectLanguage('Toto je kniha o tom, jak se dělají věci, které jsou důležité.')).toBe(
      'cs',
    );
    expect(detectLanguage('This is a book about the way that things are done.')).toBe('en');
    expect(detectLanguage('ab')).toBe('en');
  });

  it('prefers a Language line, else detects over the spec', () => {
    const project = {
      title: 'Služby',
      subtitle: '',
      topic: 'Kniha o službách a o tom, jak se navrhují pro zákazníky, kteří je používají.',
      additionalRequirements: null,
    };
    expect(documentLanguage(project, [])).toBe('cs');
    expect(documentLanguage({ ...project, additionalRequirements: 'Language: English' }, [])).toBe(
      'en',
    );
    expect(documentLanguage(undefined, [])).toBe('en');
  });
});

describe('withFigureThumbnails (close-out item 4c)', () => {
  it("points an exported Markdown's figures/ images at the project's figure thumbnails", async () => {
    const { withFigureThumbnails } = await import('./figures');
    const md =
      '![Schema](figures/fig_ab_12_page_4_1.png)\n\n*Obrázek 1.1: Schema.*\n\n![x](https://e.org/a.png)';
    const out = withFigureThumbnails(md, 'p 1');
    expect(out).toContain('/api/v1/projects/p%201/figures/fig_ab_12_page_4_1/image?size=thumb)');
    expect(out).not.toContain('](figures/');
    expect(out).toContain('](https://e.org/a.png)');
  });
});
