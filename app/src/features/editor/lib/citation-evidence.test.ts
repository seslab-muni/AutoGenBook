import { describe, expect, it } from 'vitest';

import { chipStatus, citationStatuses, type CitationEvidence } from './citation-evidence';

const evidence = (
  id: string,
  checks: NonNullable<CitationEvidence['checks']>,
  excerpt = 'text',
): CitationEvidence => ({
  id,
  sourceDoc: 'doc.pdf',
  sectionSnippet: '',
  pageNumber: 3,
  relevanceScore: null,
  kbSourceId: null,
  excerpt,
  checks,
});

const S1 = 'Univerzita vznikla roku 1348 [kb_a_page_3_1].';
const S2 = 'Byla první ve střední Evropě [kb_b_page_4_1].';
const TEXT = `${S1} ${S2} Hand-added [kb_a_page_3_1].\n`;
const EVIDENCE = [
  evidence('kb_a_page_3_1', [{ span: S1, at: S1.indexOf('['), verdict: 'supported' }]),
  evidence('kb_b_page_4_1', [{ span: S2, at: S2.indexOf('['), verdict: 'unsupported' }]),
];

describe('citation statuses (issue #367)', () => {
  it('reads each citation as checked, flagged or unchecked where the text still holds it', () => {
    const statuses = citationStatuses(TEXT, EVIDENCE);
    const at = (needle: string, from = 0) => TEXT.indexOf(needle, from);
    expect(statuses.get(at('[kb_a'))?.status).toBe('checked');
    expect(statuses.get(at('[kb_b'))?.status).toBe('flagged');
    // The same key cited again by hand: the check never saw this citation.
    expect(statuses.get(at('[kb_a', at('Hand')))?.status).toBe('unchecked');
  });

  it('makes an edited sentence unchecked, and counts the API offsets as code points', () => {
    const edited = TEXT.replace('roku 1348', 'roku 1349');
    expect(citationStatuses(edited, EVIDENCE).get(edited.indexOf('[kb_a'))?.status).toBe(
      'unchecked',
    );
    const astral = 'The set 𝒮 is closed [kb_a_page_3_1].';
    const check = {
      span: astral,
      at: Array.from(astral).indexOf('['),
      verdict: 'supported' as const,
    };
    const statuses = citationStatuses(astral, [evidence('kb_a_page_3_1', [check])]);
    expect(statuses.get(astral.indexOf('['))?.status).toBe('checked');
  });

  it('flags a cluster when any key is flagged, checks it only when all are', () => {
    const span = 'Both [kb_a_page_3_1] [kb_b_page_4_1].';
    const at = span.indexOf('[');
    const statuses = citationStatuses(span, [
      evidence('kb_a_page_3_1', [{ span, at, verdict: 'partial' }]),
      evidence('kb_b_page_4_1', [{ span, at, verdict: null }]),
    ]);
    const cluster = statuses.get(at)!;
    expect(cluster.status).toBe('unchecked');
    expect(cluster.keys).toEqual([
      { key: 'kb_a_page_3_1', status: 'checked' },
      { key: 'kb_b_page_4_1', status: 'unchecked' },
    ]);
  });

  it('gives a chip its cluster by offset, unchecked when another cluster sits there, none without statuses', () => {
    const statuses = citationStatuses(TEXT, EVIDENCE);
    expect(chipStatus(statuses, 'kb_a_page_3_1', TEXT.indexOf('[kb_a'))?.status).toBe('checked');
    expect(chipStatus(statuses, 'kb_b_page_4_1', TEXT.indexOf('[kb_a'))?.status).toBe('unchecked');
    expect(chipStatus(statuses, 'kb_a_page_3_1', null)?.status).toBe('unchecked');
    expect(chipStatus(null, 'kb_a_page_3_1', 0)).toBeNull();
  });
});
