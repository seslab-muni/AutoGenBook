import { describe, expect, it } from 'vitest';

import { describeCitation, findCitations, parseKbKey, sourceMarker } from './citation-keys';

const SID = 'f3a1c2d4_0b5e_4c1a_9d2e_7a6b5c4d3e2f_report_pdf_1a2b3c4d';
const keysIn = (text: string) => findCitations(text).map((match) => match.keys);

describe('findCitations', () => {
  it.each([
    ['kb_', `[kb_${SID}_page_3_1]`],
    ['kb_ source-level', `[kb_${SID}_page_3]`],
    ['kb_ whole source', `[kb_${SID}]`],
    ['web_', '[web_tavily_3f2a]'],
    ['RID:', '[RID:kb:report_1a2b3c4d:page_3:1]'],
    ['ref_', '[ref_smith2020]'],
    ['doi:', '[doi:10.1000.xyz-123]'],
    ['rw_', '[rw_related_4]'],
  ])('reads a %s marker', (_prefix, marker) => {
    expect(keysIn(`Claim ${marker}.`)).toEqual([[marker.slice(1, -1)]]);
  });

  it('reads adjacent markers one by one and `[a; b]` as one marker of two keys', () => {
    expect(
      keysIn('A [kb_x_1a2b3c4d_page_1_1] [web_y]. B [kb_x_1a2b3c4d_page_2_1; web_y].'),
    ).toEqual([['kb_x_1a2b3c4d_page_1_1'], ['web_y'], ['kb_x_1a2b3c4d_page_2_1', 'web_y']]);
  });

  it('keeps the legacy [@key] and \\cite{} forms', () => {
    expect(keysIn('See [@lamport_1982; @castro] and \\cite{a,b}.')).toEqual([
      ['lamport_1982', 'castro'],
      ['a', 'b'],
    ]);
  });

  it.each([
    ['a number', 'as shown [1].'],
    ['an editorial note', 'it was [sic] wrong'],
    ['bracketed prose', 'as noted [see above].'],
    ['a key without a known prefix', 'the [Note] box'],
    ['a mixed list', '[kb_x_1a2b3c4d_page_1_1; note]'],
    ['an inline link', 'a [kb_x_1a2b3c4d](https://example.com) link'],
    ['a reference link', 'a [kb_x_1a2b3c4d][ref] link'],
    ['an image', '![kb_x_1a2b3c4d]'],
    ['a footnote reference', 'text[^1] more'],
    ['a marker glued to a word', 'word[kb_x_1a2b3c4d] more'],
    ['an escaped bracket', 'a \\[kb_x_1a2b3c4d] b'],
  ])('ignores %s', (_name, text) => {
    expect(findCitations(text)).toEqual([]);
  });

  it('skips a bracket whose source is escaped (Markdown dropped the backslash)', () => {
    const text = 'a [kb_x_1a2b3c4d] b [web_y]';
    expect(findCitations(text, (i) => i === 2).map((m) => m.keys)).toEqual([['web_y']]);
  });

  it('reports each marker’s extent', () => {
    const text = 'x [web_a] y';
    expect(findCitations(text)).toEqual([{ index: 2, length: 7, keys: ['web_a'] }]);
  });
});

describe('parseKbKey', () => {
  it.each([
    [`kb_${SID}_page_3_1`, { sourceId: SID, kind: 'page', number: 3, index: 1 }],
    [`kb_${SID}_slide_4_2`, { sourceId: SID, kind: 'slide', number: 4, index: 2 }],
    [`kb_${SID}_chunk_5`, { sourceId: SID, kind: 'chunk', number: null, index: 5 }],
    [`kb_${SID}_page_9`, { sourceId: SID, kind: 'page', number: 9, index: null }],
    [`kb_${SID}`, { sourceId: SID, kind: null, number: null, index: null }],
    [
      'kb_notes_page_3_ab12cd34_page_1_2',
      { sourceId: 'notes_page_3_ab12cd34', kind: 'page', number: 1, index: 2 },
    ],
  ])('parses %s', (key, expected) => {
    expect(parseKbKey(key)).toEqual(expected);
  });

  it.each(['web_x', 'kb_a_pdf_1_page_2_1', `kb_${SID}_7`, `RID:kb:${SID}:page_3:1`])(
    'rejects %s',
    (key) => {
      expect(parseKbKey(key)).toBeNull();
    },
  );

  it('reads back the marker that cites a whole source', () => {
    expect(sourceMarker(SID)).toBe(`[kb_${SID}]`);
    expect(parseKbKey(sourceMarker(SID).slice(1, -1))?.sourceId).toBe(SID);
  });
});

describe('describeCitation', () => {
  const names = new Map([[SID, 'report.pdf']]);

  it('labels a chip with the source’s file name and the page or slide of the key', () => {
    expect(describeCitation(`kb_${SID}_page_3_1`, undefined, names)).toEqual({
      label: 'report.pdf, p. 3',
      title: 'report.pdf, p. 3',
      resolved: true,
    });
    expect(describeCitation(`kb_${SID}_slide_2_1`, undefined, names).label).toBe(
      'report.pdf, slide 2',
    );
    expect(describeCitation(`kb_${SID}`, undefined, names).label).toBe('report.pdf');
  });

  it('uses the book language’s locator terms (issue #239)', () => {
    expect(describeCitation(`kb_${SID}_page_5_1`, undefined, names, 'cs').label).toBe(
      'report.pdf, s. 5',
    );
    expect(describeCitation(`kb_${SID}_slide_2_1`, undefined, names, 'de').label).toBe(
      'report.pdf, Folie 2',
    );
    expect(describeCitation(`kb_${SID}_page_5_1`, undefined, names, 'xx').label).toBe(
      'report.pdf, p. 5',
    );
  });

  it('shows the recorded passage as the tooltip', () => {
    const citation = { id: `kb_${SID}_page_3_1`, sectionSnippet: 'The passage.' };
    expect(describeCitation(citation.id, citation, names).title).toBe('The passage.');
  });

  it('falls back to what the last run recorded, then to the bare key', () => {
    const recorded = { id: 'web_x', sourceDoc: 'A Web Page', pageNumber: 4 };
    expect(describeCitation('web_x', recorded, names)).toMatchObject({
      label: 'A Web Page, p. 4',
      resolved: true,
    });
    const rid = { id: 'RID:kb:x:page_2:1', sourceDoc: 'old.pdf', kbSourceId: SID };
    expect(describeCitation(rid.id, rid, names).label).toBe('report.pdf');
    const other = 'kb_other_1a2b3c4d_page_1_1';
    expect(describeCitation(other, undefined, names)).toMatchObject({
      label: other,
      resolved: false,
    });
  });
});

describe('legacy LaTeX and footnote citations read like the engine', () => {
  it('finds \\citep, \\citet, starred and noted \\cite, and footnote sources', () => {
    const text =
      'A \\citep{kb_a_1234abcd_page_2_1} B \\citet*[p.~3]{kb_b_1234abcd_chunk_1, kb_c_1234abcd} ' +
      'C\\footnote{Source: kb_d_1234abcd_page_1_1} D\\footnote{Zdroj: nothing here}';
    expect(findCitations(text).map((m) => m.keys)).toEqual([
      ['kb_a_1234abcd_page_2_1'],
      ['kb_b_1234abcd_chunk_1', 'kb_c_1234abcd'],
      ['kb_d_1234abcd_page_1_1'],
    ]);
  });
});
