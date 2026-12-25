import { createContext } from 'react';

import type { components } from '@/api/schema.gen';
import { clusterSignature, findCitations, mergeAdjacent } from '@/features/editor/lib/citation-keys';

/** What stands behind one key a section cites (issue #367): its excerpt and the check per citation. */
export type CitationEvidence = components['schemas']['CitationEvidence'];

/**
 * A citation's status. `checked`: the system's citation check read the excerpt and did not flag it
 * (it misses about 4 in 10 - never a person's verification); `flagged`: the check found the excerpt
 * does not state the sentence; `unchecked`: never judged - added by hand or through the copilot,
 * edited since the run, written before the check existed, or a key the check cannot judge.
 */
export type CitationStatus = 'checked' | 'flagged' | 'unchecked';

/** One citation cluster in the text: its status, and each of its keys' (in order). */
export interface ClusterStatus {
  status: CitationStatus;
  keys: { key: string; status: CitationStatus }[];
}

/** Per cluster signature, one entry per occurrence in the text, in order. */
export type CitationStatuses = ReadonlyMap<string, readonly ClusterStatus[]>;

export const NO_STATUSES: CitationStatuses = new Map();

/** The statuses of the surrounding section's citations (`citationStatuses` of its text). */
export const CitationStatusContext = createContext<CitationStatuses>(NO_STATUSES);

// Fenced blocks and inline code spans, as the engine skips them (`citation-rendering.ts:CODE`).
const CODE = /```[\s\S]*?```|~~~[\s\S]*?~~~|`[^`\n]+`/g;

function verdictStatus(verdict: CitationEvidence['checks'][number]['verdict']): CitationStatus {
  if (verdict === 'unsupported') return 'flagged';
  return verdict === 'supported' || verdict === 'partial' ? 'checked' : 'unchecked';
}

/** Where `needle` occurs in `text` (every start). */
function occurrences(text: string, needle: string): number[] {
  const out: number[] = [];
  if (!needle) return out;
  for (let at = text.indexOf(needle); at !== -1; at = text.indexOf(needle, at + 1)) out.push(at);
  return out;
}

/**
 * The status of every citation cluster of `markdown`, by signature and occurrence. A check applies
 * only where the text still holds the sentence it judged, marker included, exactly (its `span`,
 * with the marker at `at`): a citation added or edited since the run is unchecked.
 */
export function citationStatuses(
  markdown: string,
  evidence: readonly CitationEvidence[],
): CitationStatuses {
  // Marker start -> key -> status, from every check whose sentence is still in the text.
  const judged = new Map<number, Map<string, CitationStatus>>();
  for (const entry of evidence) {
    for (const check of entry.checks) {
      for (const start of occurrences(markdown, check.span)) {
        const at = start + check.at;
        const keys = judged.get(at) ?? new Map<string, CitationStatus>();
        keys.set(entry.id, verdictStatus(check.verdict));
        judged.set(at, keys);
      }
    }
  }
  const prose = markdown.replace(CODE, (code) => '\u0000'.repeat(code.length));
  const out = new Map<string, ClusterStatus[]>();
  for (const match of mergeAdjacent(prose, findCitations(prose))) {
    const known = judged.get(match.index);
    const keys = match.keys.map((key) => ({ key, status: known?.get(key) ?? 'unchecked' }));
    const status: CitationStatus = keys.some((k) => k.status === 'flagged')
      ? 'flagged'
      : keys.length > 0 && keys.every((k) => k.status === 'checked')
        ? 'checked'
        : 'unchecked';
    const signature = clusterSignature(match.keys);
    out.set(signature, [...(out.get(signature) ?? []), { status, keys }]);
  }
  return out;
}

/** The status of a cluster's `occurrence`-th chip (unchecked when the text holds no such one). */
export function clusterStatus(
  statuses: CitationStatuses,
  signature: string,
  occurrence: number,
): ClusterStatus | null {
  return statuses.get(signature)?.[occurrence] ?? null;
}

/** How a status reads: the chip's icon tooltip and accessible name. Never "verified". */
export const STATUS_LABEL: Record<CitationStatus, string> = {
  checked: 'Auto-check passed',
  flagged: 'Auto-check flagged',
  unchecked: 'Not auto-checked',
};
