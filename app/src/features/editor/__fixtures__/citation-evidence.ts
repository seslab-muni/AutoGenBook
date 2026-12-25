import { db } from '@/mocks/db';

export const EVIDENCE_PROJECT = 'book-consensus-quantum-2026';
export const EVIDENCE_NODE = 'sec-1-1';

/** A long excerpt with Czech diacritics: the dialog shows all of it, scrolling. */
export const LONG_EXCERPT = `${'Generálové se musí shodnout na společném plánu, i když někteří z nich jsou zrádci. '.repeat(40)}Konec.`;

/**
 * Issue #367: the section cites one passage the check passed, one it flagged, the second one again
 * where the check found it partly supported, and the first one again, added by hand since the run
 * (never checked).
 */
export function seedEvidence(): { k1: string; k2: string } {
  const lamport = db.sources.get('file-lamport-1982-source')!.kbSourceId;
  const castro = db.sources.get('file-castro-liskov-pbft-source')!.kbSourceId;
  const k1 = `kb_${lamport}_page_3_1`;
  const k2 = `kb_${castro}_page_2_1`;
  const s1 = `Agreement holds among loyal generals [${k1}].`;
  const s2 = `Three phases suffice for every network [${k2}].`;
  const node = db.outlineNodes.get(EVIDENCE_NODE)!;
  const base = { sectionSnippet: 'short', relevanceScore: null };
  const ragCitations = [
    { ...base, id: k1, sourceDoc: 'lamport.pdf', pageNumber: 3, kbSourceId: lamport },
    { ...base, id: k2, sourceDoc: 'PBFT_TOCS.pdf', pageNumber: 2, kbSourceId: castro },
  ];
  // The engine records the block (paragraph) each citation stands in; the hand-added one is new.
  const paragraph = `${s1} ${s2}`;
  const partly = `Signed messages shorten every proof [${k2}].`;
  db.outlineNodes.set(EVIDENCE_NODE, {
    ...node,
    contentMarkdown: `${paragraph}\n\n${partly}\n\nAdded by hand [${k1}].\n`,
    ragCitations,
  });
  db.citationEvidence.set(EVIDENCE_NODE, [
    {
      ...ragCitations[0]!,
      excerpt: LONG_EXCERPT,
      checks: [{ span: paragraph, at: paragraph.indexOf(`[${k1}]`), verdict: 'supported' }],
    },
    {
      ...ragCitations[1]!,
      excerpt: 'Nothing about networks here.',
      checks: [
        { span: paragraph, at: paragraph.indexOf(`[${k2}]`), verdict: 'unsupported' },
        { span: partly, at: partly.indexOf(`[${k2}]`), verdict: 'partial' },
      ],
    },
  ]);
  return { k1, k2 };
}
