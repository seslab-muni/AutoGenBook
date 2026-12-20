import { describe, expect, it } from 'vitest';

import type { OutlineNode } from '@/api/types';
import fixtureText from '@/features/editor/__fixtures__/figure-rendering.json?raw';

import { numberFigures, placementsOf } from './figure-numbers';
import {
  figureWords,
  findFigureReferences,
  isLoneReferences,
  paragraphAround,
  printedCaption,
  referenceForm,
  referenceText,
  startsSentence,
} from './figures';

/**
 * The fixture the engine's own test renders (`tests/engine/test_figures_pipeline.py`): the editor
 * must print the same numbers, captions and references as the assembled book.
 */
interface Fixture {
  figures: Record<string, { caption: string; label: string; table?: string[][] }>;
  chapters: { sections: string[] }[];
  expected: {
    numbers: Record<string, string>;
    languages: Record<string, { captions: string[]; references: string[][] }>;
  };
  tidy: [string, string][];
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
      (key) => (fixture.figures[key]?.table?.length ?? 0) > 0,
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
            const label = `${figure.table ? words.tableLabel : words.label} ${numbers.get(key)}`;
            return text ? `${label}: ${text}` : label;
          }),
      );
      expect(captions).toEqual(expected.captions);
    });

    it('renders references with the short label, capitalised at a sentence start', () => {
      const references = sections.map((node) => {
        const text = node.contentMarkdown;
        return findFigureReferences(text)
          .filter(({ key }) => numbers.has(key))
          .map(({ key, index, length }) => {
            const [before, after] = paragraphAround(text, index, index + length);
            const form = referenceForm(before, after, key);
            const printed = referenceText(
              words,
              numbers.get(key)!,
              startsSentence(text.slice(0, index)),
              (fixture.figures[key]?.table?.length ?? 0) > 0,
            );
            return form === 'drop' ? null : form === 'paren' ? `(${printed})` : printed;
          })
          .filter((printed): printed is string => printed !== null);
      });
      expect(references).toEqual(expected.references);
    });
  },
);

/** The fixture's `[source, as printed]` pairs, applied at marker level as the engine applies them. */
function tidy(text: string): string {
  const paragraphs = text.split(/(\n[ \t]*\n)/);
  let out = '';
  let at = 0;
  for (const [index, part] of paragraphs.entries()) {
    const start = at;
    at += part.length;
    if (index % 2 === 1) {
      out += part;
      continue;
    }
    if (isLoneReferences(part)) continue;
    let rebuilt = '';
    let pos = 0;
    for (const ref of findFigureReferences(part)) {
      if ((part.slice(0, ref.index).match(/`/g) ?? []).length % 2 === 1) continue; // inside a code span
      const [before, after] = paragraphAround(
        text,
        start + ref.index,
        start + ref.index + ref.length,
      );
      const form = referenceForm(before, after, ref.key);
      const marker = part.slice(ref.index, ref.index + ref.length);
      if (form === 'drop') {
        let cut = part.slice(pos, ref.index);
        let end = ref.index + ref.length;
        if (cut.endsWith('(') && part[end] === ')') {
          cut = cut.slice(0, -1);
          end += 1;
        }
        rebuilt += cut.replace(/[ \t]+$/, '');
        pos = end;
        continue;
      }
      rebuilt += part.slice(pos, ref.index) + (form === 'paren' ? `(${marker})` : marker);
      pos = ref.index + ref.length;
    }
    out += rebuilt + part.slice(pos);
  }
  return out.replace(/(?:\n[ \t]*\n){2,}/g, '\n\n').replace(/\n{3,}/g, '\n\n');
}

describe('references as the book prints them', () => {
  it.each(fixture.tidy)('%j', (source, printed) => {
    expect(tidy(source)).toBe(printed);
  });
});
