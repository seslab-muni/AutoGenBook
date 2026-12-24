import { describe, expect, it } from 'vitest';

import {
  locateHit,
  locatePassage,
  mergeHits,
  passageHits,
  searchBook,
  type BookHit,
  type SearchableSection,
} from './book-search';
import type { OutlineNode } from '@/api/types';
import { rankSections } from './palette-items';

function section(id: string, sectionNumber: string, contentMarkdown: string): SearchableSection {
  return { id, sectionNumber, title: `Title ${sectionNumber}`, contentMarkdown };
}

const book = [
  section('a', '1', 'Úvod do problému.\n\nByzantský konsensus je těžký.'),
  section('b', '2', 'Konsensu se dosahuje hlasováním. Viz **konsensus** a shodě\nuzlů.'),
  section('c', '3', 'Nic.'),
];
const at = (id: string, text: string, from = 0) =>
  book.find((item) => item.id === id)!.contentMarkdown.indexOf(text, from);

describe('search in the book', () => {
  it('finds words case- and accent-insensitively, from the start of a word, with offsets into the text', () => {
    const hits = searchBook(book, 'KONSENS');
    expect(hits.map((hit) => [hit.nodeId, hit.start, hit.end])).toEqual([
      ['a', at('a', 'konsens'), at('a', 'konsens') + 7],
      ['b', 0, 7],
      ['b', at('b', 'konsens'), at('b', 'konsens') + 7],
    ]);
    expect(searchBook(book, 'uvod')[0]).toMatchObject({ nodeId: 'a', start: 0, end: 4 });
    // Not inside a word, and never fuzzy.
    expect(searchBook(book, 'sensus')).toEqual([]);
    expect(searchBook(book, 'knss')).toEqual([]);
  });

  it('finds a phrase across a line break and shows it in a one-line snippet with the hit marked', () => {
    const [hit] = searchBook(book, 'shode uzlu');
    expect(hit).toMatchObject({ nodeId: 'b', start: at('b', 'shodě'), end: at('b', 'uzlů') + 4 });
    const [from, to] = hit!.snippetRanges[0]!;
    expect(hit!.snippet.slice(from, to)).toBe('shodě uzlů');
    expect(hit!.snippet).not.toContain('\n');
  });

  it('needs three characters', () => {
    expect(searchBook(book, 'ko')).toEqual([]);
  });

  it('puts passages found by meaning after the exact hits, without the ones holding an exact hit', () => {
    const exact = searchBook(book, 'hlasováním');
    const meaning = (nodeId: string, start: number, end: number): BookHit => ({
      nodeId,
      sectionNumber: '',
      title: '',
      start,
      end,
      snippet: '',
      snippetRanges: [],
      match: 'meaning',
    });
    const merged = mergeHits(exact, [meaning('b', 0, 40), meaning('a', 0, 10)]);
    expect(merged.map((hit) => [hit.nodeId, hit.match])).toEqual([
      ['b', 'exact'],
      ['a', 'meaning'],
    ]);
  });

  it("lists the server's weak matches only where the list would be empty, and only when asked", () => {
    const hit = (nodeId: string, match: BookHit['match']): BookHit => ({
      nodeId,
      sectionNumber: '',
      title: '',
      start: 0,
      end: 10,
      snippet: '',
      snippetRanges: [],
      match,
    });
    const weak = [hit('a', 'weak'), hit('b', 'weak')];
    expect(mergeHits([], weak, { weak: true }).map((h) => h.nodeId)).toEqual(['a', 'b']);
    expect(mergeHits([], weak)).toEqual([]); // the combined view
    const exact = searchBook(book, 'hlasováním');
    expect(mergeHits(exact, weak, { weak: true }).map((h) => h.match)).toEqual(['exact']);
    expect(
      mergeHits([], [hit('a', 'meaning'), ...weak], { weak: true }).map((h) => h.match),
    ).toEqual(['meaning']);
  });

  it('stays quick on a large book (140 sections of 13 kB)', () => {
    const paragraph =
      'Bezpečnost distribuovaných systémů závisí na shodě uzlů; Byzantská odolnost vyžaduje 3f+1 replik. ';
    const large = Array.from({ length: 140 }, (_, i) =>
      section(`s${i}`, String(i + 1), paragraph.repeat(Math.ceil(13_000 / paragraph.length))),
    );
    let t = performance.now();
    searchBook(large, 'odolnost');
    const cold = performance.now() - t;
    const times: number[] = [];
    for (const query of ['byz', 'byza', 'byzan', 'byzantska odolnost', 'shode uzlu']) {
      t = performance.now();
      searchBook(large, query);
      times.push(performance.now() - t);
    }
    const warm = Math.max(...times);
    console.log(
      `book search, 140 x 13 kB: first ${cold.toFixed(1)} ms (folding), then at most ${warm.toFixed(1)} ms a query`,
    );
    expect(warm).toBeLessThan(100);
  });

  it('maps offsets back where folding changes the length (decomposed accents, Hangul)', () => {
    const text = '한 konsensu cafe\u0301 cafe\u0301';
    const [hit] = searchBook([section('h', '1', text)], 'konsens');
    expect(hit).toMatchObject({ start: 2, end: 9 });
    expect(text.slice(hit!.start, hit!.end)).toBe('konsens');
  });

  it('finds the hit again in the text as the editor has it (line ends normalised, text moved)', () => {
    const raw = 'Line one\r\nLine two konsensus';
    const [hit] = searchBook([section('r', '1', raw)], 'konsensus');
    const draft = raw.replace(/\r\n/g, '\n');
    const range = locateHit(draft, 'konsensus', hit!.start, hit!.end);
    expect(draft.slice(range![0], range![1])).toBe('konsensus');
    expect(locateHit('Added. ' + draft, 'konsensus', hit!.start, hit!.end)).toEqual([
      7 + range![0],
      7 + range![1],
    ]);
    expect(locateHit('gone', 'konsensus', 0, 9)).toBeNull();
  });

  it('keeps the combined view quick: sections by title and the text together (140 x 13 kB)', () => {
    const paragraph = 'Bezpečnost distribuovaných systémů závisí na shodě uzlů a replik. ';
    const large = Array.from({ length: 140 }, (_, i) => ({
      ...section(`s${i}`, `${Math.floor(i / 10) + 1}.${(i % 10) + 1}`, paragraph.repeat(200)),
      title: `Kapitola o systémech číslo ${i}`,
    }));
    searchBook(large, 'warm up');
    const times: number[] = [];
    for (const query of ['sys', 'syst', 'system', 'systemu zavisi']) {
      const t = performance.now();
      rankSections(large as unknown as OutlineNode[], query, []);
      searchBook(large, query);
      times.push(performance.now() - t);
    }
    console.log(`combined view, 140 x 13 kB: at most ${Math.max(...times).toFixed(1)} ms a query`);
    expect(Math.max(...times)).toBeLessThan(100);
  });
});

describe("the server's passages", () => {
  const result = (
    nodeId: string,
    start: number,
    end: number,
    match: 'exact' | 'meaning' | 'both' | 'weak',
  ) => ({
    nodeId,
    sectionNumber: 'stale',
    title: 'stale',
    start,
    end,
    snippet: 'Konsensu se dosahuje hlasováním.',
    score: 0.5,
    match,
  });

  it('become hits of the list with the passage as the outline has it; unknown sections are left out', () => {
    const hits = passageHits(
      [result('b', 0, 32, 'meaning'), result('gone', 0, 5, 'meaning'), result('b', 0, 32, 'both')],
      book,
      'konsensu',
    );
    expect(hits).toHaveLength(2);
    expect(hits[0]).toMatchObject({
      nodeId: 'b',
      sectionNumber: '2',
      title: 'Title 2',
      passage: 'Konsensu se dosahuje hlasováním.',
      snippetRanges: [],
      match: 'meaning',
    });
    // Found by its words as well: they are marked in the snippet.
    expect(hits[1]!.snippetRanges).toEqual([[0, 8]]);
    // A weak match marks nothing, even a word it shares with the query.
    expect(passageHits([result('b', 0, 32, 'weak')], book, 'konsensu')[0]!.snippetRanges).toEqual(
      [],
    );
  });

  it('are left out when the text here is not the one the server cut them from', () => {
    // The server answered for the text before "Nový úvod. " was added: its offsets now point elsewhere.
    const intro = 'Úplně nový a dlouhý úvodní odstavec. ';
    const edited = [section('b', '2', `${intro}${book[1]!.contentMarkdown}`)];
    expect(passageHits([result('b', 0, 32, 'meaning')], edited, 'x')).toEqual([]);
    const moved = result('b', intro.length, intro.length + 32, 'meaning');
    expect(passageHits([moved], edited, 'x')).toHaveLength(1);
  });

  it("are kept when the server's plain text differs from the Markdown only in markup", () => {
    const passages = [
      section('f', '4', '![Architektura](figures/arch.png)'),
      section(
        'c',
        '5',
        'Každý `Promise`s se **při**pojí k frontě [kb_alter_2008_1a2b3c4d_page_3] a [odkazu](http://x).',
      ),
    ];
    const at = (id: string, snippet: string, end: number) => ({
      ...result(id, 0, end, 'meaning'),
      snippet,
    });
    const hits = passageHits(
      [
        at('f', 'Architektura', passages[0]!.contentMarkdown.length),
        at(
          'c',
          'Každý Promises se připojí k frontě a odkazu.',
          passages[1]!.contentMarkdown.length,
        ),
      ],
      passages,
      'x',
    );
    expect(hits.map((hit) => hit.nodeId)).toEqual(['f', 'c']);
  });

  it('mark every query word in the snippet, in other forms too', () => {
    const [hit] = passageHits(
      [{ ...result('b', 0, 32, 'both'), snippet: 'Konsensu se dosahuje hlasováním.' }],
      book,
      'hlasování konsensus',
    );
    expect(hit!.snippetRanges).toEqual([
      [0, 8],
      [21, 31],
    ]);
    // A short word only whole: "for" does not mark "format".
    const [short] = passageHits(
      [{ ...result('b', 0, 32, 'exact'), snippet: 'Konsensu se dosahuje hlasováním.' }],
      book,
      'konsensu dos',
    );
    expect(short!.snippetRanges).toEqual([[0, 8]]);
  });

  it('are found again in an edited text, nearest to where they were, or not at all', () => {
    const passage = 'Konsensu se dosahuje.';
    expect(locatePassage(`${passage} x`, passage, 0)).toEqual([0, passage.length]);
    expect(locatePassage(`Nový úvod. ${passage}`, passage, 0)).toEqual([11, 11 + passage.length]);
    const twice = `${passage} a ${passage}`;
    expect(locatePassage(twice, passage, 20)).toEqual([24, 24 + passage.length]);
    expect(locatePassage('Jiný text.', passage, 0)).toBeNull();
    expect(locatePassage('cokoli', '', 0)).toBeNull();
  });

  it('join after the exact hits, unless they hold one', () => {
    const exact = searchBook(book, 'hlasovanim');
    const others = passageHits(
      [
        result('b', 0, 32, 'meaning'),
        { ...result('a', 0, 17, 'meaning'), snippet: 'Úvod do problému.' },
      ],
      book,
      'x',
    );
    const merged = mergeHits(exact, others);
    expect(merged.map((hit) => [hit.nodeId, hit.match])).toEqual([
      ['b', 'exact'],
      ['a', 'meaning'],
    ]);
  });
});
