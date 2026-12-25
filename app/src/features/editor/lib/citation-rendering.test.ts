import { describe, expect, it } from 'vitest';

import type { BibliographyEntry } from '@/api/types';

import {
  citationsAsLabels,
  citationSignatures,
  clusterLabeler,
  clusterReferences,
  describeCluster,
  entriesForClusters,
  parentheticalInner,
  toRendering,
} from './citation-rendering';

/**
 * Each text with the signatures the engine computes for it (`merge_adjacent(text,
 * find_citations(text))` then `cluster_signature`, recorded from `engine/assemble/citations.py`).
 */
const ENGINE_CASES: [string, string[]][] = [
  [
    'A [kb_a_1a2b3c4d_page_3_1] [kb_b_1a2b3c4d_page_7] end.',
    ['kb_a_1a2b3c4d_page_3_1|kb_b_1a2b3c4d_page_7'],
  ],
  ['A [kb_a_1a2b3c4d_page_3_1; web_x] end.', ['kb_a_1a2b3c4d_page_3_1|web_x']],
  ['A [kb_a_1a2b3c4d]  [web_x] end.', ['kb_a_1a2b3c4d|web_x']],
  ['A [kb_a_1a2b3c4d]\n[web_x] end.', ['kb_a_1a2b3c4d', 'web_x']],
  ['A [kb_a_1a2b3c4d], [web_x] end.', ['kb_a_1a2b3c4d', 'web_x']],
  ['A [kb_a_1a2b3c4d] [kb_a_1a2b3c4d] [web_x].', ['kb_a_1a2b3c4d|web_x']],
  ['A [kb_a_1a2b3c4d; kb_a_1a2b3c4d].', ['kb_a_1a2b3c4d|kb_a_1a2b3c4d']],
  ['A [kb_a_1a2b3c4d][web_x].', []],
  ['A [kb_a_1a2b3c4d] `[web_x]` [web_y].', ['kb_a_1a2b3c4d', 'web_y']],
  ['Code `[web_x]` and ```\n[web_y]\n``` then [web_z]; [1] and [sic].', ['web_z']],
  ['A\t[web_x]\t[web_y] word[web_z] ![web_q]', ['web_x', 'web_y']],
];

describe('citationSignatures', () => {
  it.each(ENGINE_CASES)('groups %j into the clusters the engine renders', (text, expected) => {
    expect(citationSignatures(text)).toEqual(expected);
  });
});

const ENTRIES: BibliographyEntry[] = [
  {
    kbSourceId: 'vargo_1a2b3c4d',
    sourceId: 'src-vargo',
    label: '[1]',
    markdown: 'VARGO, S. L. *Service science*. 2009.',
    text: 'VARGO, S. L. Service science. 2009.',
    status: 'verified',
  },
  {
    kbSourceId: 'web_x',
    sourceId: null,
    label: '[2]',
    markdown: 'Some page. <https://example.org>',
    text: 'Some page. https://example.org',
    status: null,
  },
];

const RENDERING = toRendering({
  style: { id: 'iso690-numeric-en', title: 'ISO 690', format: 'numeric' },
  language: 'cs',
  clusters: { 'kb_vargo_1a2b3c4d_page_3_1|web_x': { markdown: '\\[1, 2\\]', text: '[1, 2]' } },
  bibliography: ENTRIES,
  unresolved: [],
});
const NAMES = new Map([['vargo_1a2b3c4d', 'Vargo2009.pdf']]);
const RAG = new Map([
  [
    'kb_vargo_1a2b3c4d_page_3_1',
    { id: 'kb_vargo_1a2b3c4d_page_3_1', sectionSnippet: 'Service is the basis of exchange.' },
  ],
]);

describe('describeCluster', () => {
  it('reads as the style renders the cluster', () => {
    expect(describeCluster('kb_vargo_1a2b3c4d_page_3_1|web_x', RAG, NAMES, RENDERING)).toEqual({
      label: '[1, 2]',
      resolved: true,
    });
  });

  it('falls back to the sources and pages of a cluster not rendered yet', () => {
    expect(
      describeCluster('kb_vargo_1a2b3c4d_page_9|kb_other_0000abcd', RAG, NAMES, RENDERING),
    ).toEqual({ label: 'Vargo2009.pdf, s. 9; kb_other_0000abcd', resolved: true });
  });
});

describe('clusterReferences', () => {
  it("gives each cited work's entry with the passages the cluster points at", () => {
    const references = clusterReferences(
      'kb_vargo_1a2b3c4d_page_3_1|kb_vargo_1a2b3c4d_page_5|web_x',
      RAG,
      NAMES,
      RENDERING,
    );
    expect(references).toHaveLength(2);
    expect(references[0]!.entry?.label).toBe('[1]');
    expect(references[0]!.passages).toEqual([
      {
        key: 'kb_vargo_1a2b3c4d_page_3_1',
        locator: 's. 3',
        snippet: 'Service is the basis of exchange.',
      },
      { key: 'kb_vargo_1a2b3c4d_page_5', locator: 's. 5', snippet: null },
    ]);
    expect(references[1]!.entry?.kbSourceId).toBe('web_x');
  });
});

describe('entriesForClusters', () => {
  it("keeps the style's order and the works the clusters cite", () => {
    expect(
      entriesForClusters(['web_x'], RAG, RENDERING, ENTRIES).map((entry) => entry.kbSourceId),
    ).toEqual(['web_x']);
    expect(
      entriesForClusters(['web_x', 'kb_vargo_1a2b3c4d'], RAG, RENDERING, ENTRIES).map(
        (entry) => entry.kbSourceId,
      ),
    ).toEqual(['vargo_1a2b3c4d', 'web_x']);
  });
});

describe('citationsAsLabels', () => {
  const rendering = toRendering({
    style: 'apa',
    language: 'cs',
    clusters: { kb_a_1a2b3c4d_page_11_1: { text: '(Vargo, 2008, s. 11)' } },
    bibliography: [],
  } as never);
  const names = new Map([['b_1a2b3c4d', 'report.pdf']]);
  const label = clusterLabeler(names, rendering);

  it('writes each cluster out as the style renders it, else its source and page in brackets', () => {
    expect(
      citationsAsLabels(
        'The excerpt [kb_a_1a2b3c4d_page_11_1] contradicts [kb_b_1a2b3c4d_page_3] [kb_b_1a2b3c4d_page_4].',
        label,
      ),
    ).toBe('The excerpt (Vargo, 2008, s. 11) contradicts (report.pdf, s. 3; report.pdf, s. 4).');
  });

  it('keeps a marker nothing names, code, and brackets that are no citation as they are', () => {
    expect(
      citationsAsLabels(
        'See [1], [sic], [kb_gone_9f9f9f9f_page_2], `[kb_b_1a2b3c4d_page_3]` and [kb_b_1a2b3c4d_page_3].',
        label,
      ),
    ).toBe(
      'See [1], [sic], [kb_gone_9f9f9f9f_page_2], `[kb_b_1a2b3c4d_page_3]` and (report.pdf, s. 3).',
    );
  });

  it('leaves every marker alone without a labeler', () => {
    expect(citationsAsLabels('A [kb_b_1a2b3c4d_page_3].', () => null)).toBe(
      'A [kb_b_1a2b3c4d_page_3].',
    );
  });
});

describe('parentheticalInner', () => {
  it('reads a cluster printed as one parenthesis, nothing else', () => {
    expect(parentheticalInner('(9, s. 1)')).toBe('9, s. 1');
    expect(parentheticalInner('(Alter, 2008, p. 3)')).toBe('Alter, 2008, p. 3');
    expect(parentheticalInner('(Smith (ed.), 2020)')).toBe('Smith (ed.), 2020');
    expect(parentheticalInner('[9]')).toBeNull();
    expect(parentheticalInner('(a) and (b)')).toBeNull();
    expect(parentheticalInner('Alter (2008)')).toBeNull();
  });
});
