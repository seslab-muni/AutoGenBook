import { createContext } from 'react';

import type { components } from '@/api/schema.gen';
import {
  clusterSignature,
  findCitations,
  mergeAdjacent,
} from '@/features/editor/lib/citation-keys';

/** What stands behind one key a section cites (issue #367): its excerpt and the check per citation. */
export type CitationEvidence = components['schemas']['CitationEvidence'];

/**
 * A citation's status. `checked`: the system's citation check read the excerpt and did not flag it
 * (it misses about 4 in 10 - never a person's verification); `flagged`: the check found the excerpt
 * does not state the sentence; `unchecked`: never judged - added by hand or through the copilot,
 * edited since the run, written before the check existed, or a key the check cannot judge.
 */
export type CitationStatus = 'checked' | 'flagged' | 'unchecked';

/**
 * One citation cluster in the text: its status, and each of its keys' (in order) with the excerpt
 * that citation read (absent: not judged here - the key's own excerpt is all there is).
 */
export interface ClusterStatus {
  status: CitationStatus;
  keys: { key: string; status: CitationStatus; excerpt?: string }[];
}

/** Per citation cluster of the text, by the (UTF-16) offset its marker starts at. */
export type CitationStatuses = ReadonlyMap<number, ClusterStatus>;

export const NO_STATUSES: CitationStatuses = new Map();

/**
 * The statuses of the surrounding section's citations (`citationStatuses` of its current text), or
 * null where none apply (a figure caption, a margin card): a chip there shows no status.
 */
export const CitationStatusContext = createContext<CitationStatuses | null>(null);

/**
 * Where the Markdown being rendered starts in the section's text: 0 for the section itself, the
 * block's offset for a block atom of the Write view (a table, a callout) rendered on its own.
 */
export const CitationOffsetBase = createContext(0);

// Fenced blocks and inline code spans, as the engine skips them (`citation-rendering.ts:CODE`).
const CODE = /```[\s\S]*?```|~~~[\s\S]*?~~~|`[^`\n]+`/g;

type Check = NonNullable<CitationEvidence['checks']>[number];

function verdictStatus(verdict: Check['verdict']): CitationStatus {
  if (verdict === 'unsupported') return 'flagged';
  return verdict === 'supported' || verdict === 'partial' ? 'checked' : 'unchecked';
}

// What may stand on a line before a block: nothing, or a list item's bullet (the engine's block
// starts after it; a numbered item keeps its number).
const BLOCK_PREFIX = /^[ \t]*(?:[-*+][ \t]+)?$/;

/**
 * Where `block` occurs in `text` as a whole block: from a line's start (after a bullet) to a line's
 * end. A sentence edited before or after the judged one, inside the same paragraph, is no match.
 */
function blocks(text: string, block: string): number[] {
  const out: number[] = [];
  if (!block) return out;
  for (let at = text.indexOf(block); at !== -1; at = text.indexOf(block, at + 1)) {
    const end = at + block.length;
    const lineStart = text.lastIndexOf('\n', at - 1) + 1;
    if (
      BLOCK_PREFIX.test(text.slice(lineStart, at)) &&
      (end === text.length || text[end] === '\n')
    ) {
      out.push(at);
    }
  }
  return out;
}

/** `at` code points into `text`, in UTF-16 code units (the API counts code points). */
function utf16(text: string, at: number): number {
  return Array.from(text).slice(0, at).join('').length;
}

/**
 * The status of every citation cluster of `markdown`, by where its marker starts. A check applies
 * only where the text still holds the block it judged - its paragraph or list item, markers
 * included - exactly and whole (its `span`, with the marker at `at`): a citation added, or a block
 * edited, since the run is unchecked.
 */
export function citationStatuses(
  markdown: string,
  evidence: readonly CitationEvidence[],
): CitationStatuses {
  // Marker start -> key -> status, from every check whose sentence is still in the text.
  const judged = new Map<number, Map<string, { status: CitationStatus; excerpt: string }>>();
  for (const entry of evidence) {
    for (const check of entry.checks ?? []) {
      const at = utf16(check.span, check.at);
      const read = {
        status: verdictStatus(check.verdict),
        excerpt: check.excerpt || entry.excerpt || '',
      };
      for (const start of blocks(markdown, check.span)) {
        const keys = judged.get(start + at) ?? new Map<string, typeof read>();
        keys.set(entry.id, read);
        judged.set(start + at, keys);
      }
    }
  }
  const prose = markdown.replace(CODE, (code) => '\u0000'.repeat(code.length));
  const out = new Map<number, ClusterStatus>();
  for (const match of mergeAdjacent(prose, findCitations(prose))) {
    const known = judged.get(match.index);
    const keys = match.keys.map((key) => {
      const read = known?.get(key);
      return read
        ? { key, status: read.status, excerpt: read.excerpt }
        : { key, status: 'unchecked' as const };
    });
    const status: CitationStatus = keys.some((k) => k.status === 'flagged')
      ? 'flagged'
      : keys.length > 0 && keys.every((k) => k.status === 'checked')
        ? 'checked'
        : 'unchecked';
    out.set(match.index, { status, keys });
  }
  return out;
}

/**
 * A chip's status: the cluster at `offset` when it is this cluster, else unchecked (a chip the
 * text no longer places there); null where no statuses apply.
 */
export function chipStatus(
  statuses: CitationStatuses | null,
  signature: string,
  offset: number | null | undefined,
): ClusterStatus | null {
  if (statuses === null) return null;
  const found = offset == null ? undefined : statuses.get(offset);
  if (found && clusterSignature(found.keys.map((k) => k.key)) === signature) return found;
  const keys = signature.split('|').filter(Boolean);
  return { status: 'unchecked', keys: keys.map((key) => ({ key, status: 'unchecked' as const })) };
}

/** How a status reads: the chip's icon tooltip and accessible name. Never "verified". */
export const STATUS_LABEL: Record<CitationStatus, string> = {
  checked: 'Auto-check passed',
  flagged: 'Auto-check flagged',
  unchecked: 'Not auto-checked',
};
