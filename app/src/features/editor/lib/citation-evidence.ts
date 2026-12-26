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
 * A citation's status. `checked`: the system's citation check read the excerpt and found it states
 * the sentence (on the labelled set about 1 passed citation in 10 is not truly supported,
 * docs/ENGINE_REWRITE.md A.9 - never a person's verification);
 * `partial`: the check found the excerpt states part of the sentence, not all of it - information
 * for the author, never a review card; `flagged`: the check found the excerpt does not state the
 * sentence; `unchecked`: never judged - added by hand or through the copilot, edited since the run,
 * written before the check existed, or a key the check cannot judge.
 */
export type CitationStatus = 'checked' | 'partial' | 'flagged' | 'unchecked';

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
  if (verdict === 'partial') return 'partial';
  return verdict === 'supported' ? 'checked' : 'unchecked';
}

/**
 * A cluster's status from its keys': flagged when one is; else, once every key was judged, passed
 * when one key states the sentence, partly supported when each states only part of it; else not
 * auto-checked.
 */
function clusterStatus(keys: readonly { status: CitationStatus }[]): CitationStatus {
  if (keys.some((k) => k.status === 'flagged')) return 'flagged';
  if (keys.length === 0 || keys.some((k) => k.status === 'unchecked')) return 'unchecked';
  return keys.some((k) => k.status === 'checked') ? 'checked' : 'partial';
}

// The engine's blocks (`engine/pipeline/support.py:_segments`): a paragraph is a run of prose lines
// up to a blank line, a line that is not prose or a list item; a list item's block starts after its
// bullet (a numbered item keeps its number), any other block at its line's start (indentation kept).
const BLOCK_PREFIX = /^(?:[ \t]*[-*+][ \t]+)?$/;
const NOT_PROSE = /^\s*(#{1,6}\s|!\[|\||\$\$|```|~~~|<)/;
const LIST_ITEM = /^\s*(?:[-*+]\s+|\d+[.)]\s+)/;

/** Whether a neighbouring line ends a block there: blank, the text's edge, not prose, a list item. */
function ends(line: string | null, listItemsToo: boolean): boolean {
  return (
    line === null || !line.trim() || NOT_PROSE.test(line) || (listItemsToo && LIST_ITEM.test(line))
  );
}

/**
 * The starts of the lines of `text` inside a display-math block after its opening line, up to the
 * line that closes it (`x = y $$` included): the engine reads them as lines that are not prose.
 */
function mathLines(text: string): Set<number> {
  const out = new Set<number>();
  let inMath = false;
  for (let start = 0; start <= text.length;) {
    const newline = text.indexOf('\n', start);
    const end = newline === -1 ? text.length : newline;
    const stripped = text.slice(start, end).trim();
    if (inMath) {
      out.add(start);
      inMath = !stripped.endsWith('$$');
    } else if (NOT_PROSE.test(text.slice(start, end))) {
      inMath =
        stripped.startsWith('$$') && (stripped === '$$' || !stripped.slice(2).endsWith('$$'));
    }
    if (newline === -1) break;
    start = newline + 1;
  }
  return out;
}

/** The line of `text` that `index` stands on (without its newline). */
function lineAt(text: string, index: number): string {
  const start = text.lastIndexOf('\n', index - 1) + 1;
  const end = text.indexOf('\n', index);
  return text.slice(start, end === -1 ? undefined : end);
}

/**
 * Where `block` occurs in `text` as one of its blocks, whole: from a line's start (after a bullet) to
 * a line's end, with nothing on the lines around it the engine would have joined to it. A sentence
 * or a line added before or after the judged one, inside the same paragraph, is no match.
 */
function blocks(text: string, block: string): number[] {
  const out: number[] = [];
  if (!block) return out;
  const math = text.includes('$$') ? mathLines(text) : null;
  for (let at = text.indexOf(block); at !== -1; at = text.indexOf(block, at + 1)) {
    const end = at + block.length;
    const lineStart = text.lastIndexOf('\n', at - 1) + 1;
    if (
      !BLOCK_PREFIX.test(text.slice(lineStart, at)) ||
      (end !== text.length && text[end] !== '\n')
    ) {
      continue;
    }
    const first = lineAt(text, at);
    // A line that is not prose (or inside display math) is never judged: no verdict carries onto it.
    if (NOT_PROSE.test(first) || math?.has(lineStart)) continue;
    // A list item may follow another line; a paragraph may not.
    const separate = LIST_ITEM.test(first);
    const before = lineStart === 0 ? null : lineAt(text, lineStart - 1);
    const beforeIsMath = lineStart > 0 && !!math?.has(text.lastIndexOf('\n', lineStart - 2) + 1);
    const after = end === text.length ? null : lineAt(text, end + 1);
    // The engine starts a new block at a list item or a line that is not prose, whatever precedes it.
    if ((separate || beforeIsMath || ends(before, false)) && ends(after, true)) out.push(at);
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
    out.set(match.index, { status: clusterStatus(keys), keys });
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
  partial: 'Auto-check found partial support',
  flagged: 'Auto-check flagged',
  unchecked: 'Not auto-checked',
};
