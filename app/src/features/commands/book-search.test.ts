import { describe, expect, it } from 'vitest';

import { mergeHits, searchBook, type BookHit, type SearchableSection } from './book-search';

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
    expect(warm).toBeLessThan(50);
  });
});
