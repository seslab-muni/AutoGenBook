import { describe, expect, it } from 'vitest';

import type { OutlineNode } from '@/api/types';
import fixtureText from '@/features/editor/__fixtures__/figure-rendering.json?raw';

import { numberFigures, placementsOf } from './figure-numbers';
import {
  figureWords,
  findFigureReferences,
  printedCaption,
  referenceText,
  startsSentence,
} from './figures';

/**
 * The fixture the engine's own test renders (`tests/engine/test_figures_pipeline.py`): the editor
 * must print the same numbers, captions and references as the assembled book.
 */
interface Fixture {
  figures: Record<string, { caption: string; label: string }>;
  chapters: { sections: string[] }[];
  expected: {
    numbers: Record<string, string>;
    languages: Record<string, { captions: string[]; references: string[][] }>;
  };
}
const fixture = JSON.parse(fixtureText) as Fixture;

function outline(): OutlineNode[] {
  return fixture.chapters.flatMap((chapter, c) => [
    { id: `ch${c}`, parentId: null, orderIndex: c, contentMarkdown: '' } as OutlineNode,
    ...chapter.sections.map(
      (body, s) =>
        ({
          id: `s${c}.${s}`,
          parentId: `ch${c}`,
          orderIndex: s,
          contentMarkdown: body,
        }) as OutlineNode,
    ),
  ]);
}

describe.each(Object.keys(fixture.expected.languages))(
  'figures as the book prints them (%s)',
  (language) => {
    const expected = fixture.expected.languages[language]!;
    const words = figureWords(language);
    const flat = outline();
    const { numbers, placedIn } = numberFigures(
      flat,
      (node) => node.contentMarkdown,
      (key) => key in fixture.figures,
    );
    const sections = flat.filter((node) => node.parentId !== null);

    it('numbers per chapter', () => {
      expect(Object.fromEntries(numbers)).toEqual(fixture.expected.numbers);
    });

    it('prints each figure once with its caption', () => {
      const captions = sections.flatMap((node) =>
        placementsOf(node.contentMarkdown)
          .filter(({ key }) => placedIn.get(key) === node.id)
          .filter(({ key }, index, all) => all.findIndex((item) => item.key === key) === index)
          .map(({ key, caption }) => {
            const figure = fixture.figures[key]!;
            const text = printedCaption(caption, figure.caption, figure.label);
            const label = `${words.label} ${numbers.get(key)}`;
            return text ? `${label}: ${text}` : label;
          }),
      );
      expect(captions).toEqual(expected.captions);
    });

    it('renders references with the short label, capitalised at a sentence start', () => {
      const references = sections.map((node) =>
        findFigureReferences(node.contentMarkdown)
          .filter(({ key }) => numbers.has(key))
          .map(({ key, index }) =>
            referenceText(
              words,
              numbers.get(key)!,
              startsSentence(node.contentMarkdown.slice(0, index)),
            ),
          ),
      );
      expect(references).toEqual(expected.references);
    });
  },
);
