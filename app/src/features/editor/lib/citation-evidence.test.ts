import { describe, expect, it } from 'vitest';

import { chipStatus, citationStatuses, type CitationEvidence } from './citation-evidence';

type Checks = NonNullable<CitationEvidence['checks']>;

const evidence = (id: string, checks: Checks, excerpt = 'text'): CitationEvidence => ({
  id,
  sourceDoc: 'doc.pdf',
  sectionSnippet: '',
  pageNumber: 3,
  relevanceScore: null,
  kbSourceId: null,
  excerpt,
  checks,
});

// One paragraph, as the engine records it: the block each of its citations stands in.
const PARAGRAPH =
  'Univerzita vznikla roku 1348 [kb_a_page_3_1]. Byla první ve střední Evropě [kb_b_page_4_1].';
const TEXT = `${PARAGRAPH}\n\nHand-added [kb_a_page_3_1].\n`;
const at = (text: string, needle: string, from = 0) => text.indexOf(needle, from);
const EVIDENCE = [
  evidence('kb_a_page_3_1', [
    { span: PARAGRAPH, at: at(PARAGRAPH, '[kb_a'), verdict: 'supported' },
  ]),
  evidence('kb_b_page_4_1', [
    { span: PARAGRAPH, at: at(PARAGRAPH, '[kb_b'), verdict: 'unsupported', excerpt: 'window' },
  ]),
];

describe('citation statuses (issue #367)', () => {
  it('reads each citation as checked, flagged or unchecked where its block still stands', () => {
    const statuses = citationStatuses(TEXT, EVIDENCE);
    expect(statuses.get(at(TEXT, '[kb_a'))).toEqual({
      status: 'checked',
      keys: [{ key: 'kb_a_page_3_1', status: 'checked', excerpt: 'text' }],
    });
    // The citation's own excerpt when it read another window than the key's first one.
    expect(statuses.get(at(TEXT, '[kb_b'))?.keys[0]).toMatchObject({
      status: 'flagged',
      excerpt: 'window',
    });
    // The same key cited again by hand: the check never saw this citation.
    expect(statuses.get(at(TEXT, '[kb_a', at(TEXT, 'Hand')))?.status).toBe('unchecked');
  });

  it('makes every citation of an edited block unchecked: in the sentence, before it, after it', () => {
    for (const edited of [
      TEXT.replace('roku 1348', 'roku 1349'),
      TEXT.replace('Univerzita vznikla', 'Není pravda, že Univerzita vznikla'),
      TEXT.replace('Evropě [kb_b_page_4_1].', 'Evropě [kb_b_page_4_1]. Ne.'),
    ]) {
      const statuses = citationStatuses(edited, EVIDENCE);
      expect(statuses.get(at(edited, '[kb_a'))?.status).toBe('unchecked');
      expect(statuses.get(at(edited, '[kb_b'))?.status).toBe('unchecked');
    }
  });

  it('makes a paragraph unchecked when a line is added to it, above or below', () => {
    for (const edited of [
      `Není pravda, že\n${TEXT}`,
      TEXT.replace(PARAGRAPH, `${PARAGRAPH}\nA new line.`),
    ]) {
      expect(citationStatuses(edited, EVIDENCE).get(at(edited, '[kb_a'))?.status).toBe('unchecked');
    }
    const headed = `# Heading\n${TEXT}`;
    expect(citationStatuses(headed, EVIDENCE).get(at(headed, '[kb_a'))?.status).toBe('checked');
  });

  it('matches a list item from after its bullet, and no longer once text is added to it', () => {
    const item = 'Founded in 1348 [kb_a_page_3_1]';
    const checks: Checks = [{ span: item, at: at(item, '['), verdict: 'supported' }];
    const list = `Intro.\n\n- ${item}\n- Another\n`;
    expect(
      citationStatuses(list, [evidence('kb_a_page_3_1', checks)]).get(at(list, '['))?.status,
    ).toBe('checked');
    const longer = list.replace(item, `${item} by nobody at all`);
    expect(
      citationStatuses(longer, [evidence('kb_a_page_3_1', checks)]).get(at(longer, '['))?.status,
    ).toBe('unchecked');
  });

  it('counts the API offsets as code points', () => {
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
    const marker = span.indexOf('[');
    const statuses = citationStatuses(span, [
      evidence('kb_a_page_3_1', [{ span, at: marker, verdict: 'partial' }]),
      evidence('kb_b_page_4_1', [{ span, at: marker, verdict: null }]),
    ]);
    const cluster = statuses.get(marker)!;
    expect(cluster.status).toBe('unchecked');
    expect(cluster.keys.map((k) => k.status)).toEqual(['partial', 'unchecked']);
  });

  it('reads a partial verdict as its own status: partly supported unless another key states it', () => {
    const span = 'Both [kb_a_page_3_1] [kb_b_page_4_1].';
    const marker = span.indexOf('[');
    const cluster = (a: string | null, b: string | null) =>
      citationStatuses(span, [
        evidence('kb_a_page_3_1', [{ span, at: marker, verdict: a as 'partial' }]),
        evidence('kb_b_page_4_1', [{ span, at: marker, verdict: b as 'partial' }]),
      ]).get(marker)!.status;
    expect(cluster('partial', 'partial')).toBe('partial');
    expect(cluster('partial', 'supported')).toBe('checked');
    expect(cluster('partial', 'unsupported')).toBe('flagged');
    expect(cluster('supported', 'supported')).toBe('checked');
    // Every key must have been judged: one the check could not judge leaves the cluster unchecked.
    expect(cluster('supported', null)).toBe('unchecked');
    expect(cluster('partial', null)).toBe('unchecked');
    const alone = 'One [kb_a_page_3_1].';
    const one = citationStatuses(alone, [
      evidence('kb_a_page_3_1', [{ span: alone, at: alone.indexOf('['), verdict: 'partial' }]),
    ]);
    expect(one.get(alone.indexOf('['))!.status).toBe('partial');
    // Like the others, only while the judged paragraph stands unchanged.
    const edited = 'One more [kb_a_page_3_1].';
    const after = citationStatuses(edited, [
      evidence('kb_a_page_3_1', [{ span: alone, at: alone.indexOf('['), verdict: 'partial' }]),
    ]);
    expect(after.get(edited.indexOf('['))!.status).toBe('unchecked');
  });

  it('gives a chip its cluster by offset, unchecked when another cluster sits there, none without statuses', () => {
    const statuses = citationStatuses(TEXT, EVIDENCE);
    expect(chipStatus(statuses, 'kb_a_page_3_1', at(TEXT, '[kb_a'))?.status).toBe('checked');
    expect(chipStatus(statuses, 'kb_b_page_4_1', at(TEXT, '[kb_a'))?.status).toBe('unchecked');
    expect(chipStatus(statuses, 'kb_a_page_3_1', null)?.status).toBe('unchecked');
    expect(chipStatus(null, 'kb_a_page_3_1', 0)).toBeNull();
  });
});
