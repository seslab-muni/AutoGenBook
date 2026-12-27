import { CodePointIndex } from '@/features/editor/lib/anchors';
import { findCitations } from '@/features/editor/lib/citation-keys';
import type { Hunk } from '@/features/editor/lib/card-payloads';

/** A run of text in a diff block: unchanged context, text the suggestion removes, or text it adds. */
export interface DiffSegment {
  type: 'context' | 'removed' | 'added';
  text: string;
}

/** One hunk with the text around it, ready to render. */
export interface DiffBlock {
  /** Index into the suggestion's `hunks` (what `hunkIndexes` refers to). */
  hunkIndex: number;
  segments: DiffSegment[];
  /** The context was cut: the block does not start / end at the edge of the text. */
  cutBefore: boolean;
  cutAfter: boolean;
  /** Characters removed and added, for a size hint. */
  removedLength: number;
  addedLength: number;
  /** A proofread's kind of correction (`Hunk.kind`); null for a revision. */
  kind: string | null;
}

export interface DiffOptions {
  /** Characters of unchanged text to show on each side of a hunk. */
  context?: number;
  /** Code-point range the context may not leave (a range suggestion shows its range only). */
  range?: { start: number; end: number } | null;
}

const DEFAULT_CONTEXT = 60;

/** Display text: the API's originals may carry CR LF, which would show as stray line breaks. */
function clean(text: string): string {
  return text.replace(/\r/g, '');
}

function isLow(text: string, index: number): boolean {
  const unit = text.charCodeAt(index);
  return unit >= 0xdc00 && unit <= 0xdfff;
}

/** Start of the context before a hunk, snapped to a word boundary so a word is not shown cut in half. */
function contextStart(text: string, hunkStart: number, floor: number, context: number): number {
  let from = Math.max(floor, hunkStart - context);
  if (from > floor) {
    // Never start in the middle of a surrogate pair, and prefer to start after a space.
    if (isLow(text, from)) from += 1;
    const space = text.indexOf(' ', from);
    if (space !== -1 && space < hunkStart && space - from < context / 2) from = space + 1;
  }
  return Math.min(from, hunkStart);
}

function contextEnd(text: string, hunkEnd: number, ceiling: number, context: number): number {
  let to = Math.min(ceiling, hunkEnd + context);
  if (to < ceiling) {
    if (isLow(text, to)) to -= 1;
    const space = text.lastIndexOf(' ', to);
    if (space > hunkEnd && to - space < context / 2) to = space;
  }
  return Math.max(to, hunkEnd);
}

/**
 * Builds one block per hunk of a suggestion from the API's hunks. `hunks` hold offsets in Unicode
 * code points into `original` (`original[start:end] == removed`); JavaScript strings are UTF-16, so
 * every offset goes through {@link CodePointIndex} before the text is sliced. The context of a
 * hunk stops where the neighbouring hunk's changed text begins, so no text is shown twice as
 * context of one and as a change of the other.
 */
export function buildDiffBlocks(
  original: string,
  hunks: readonly Hunk[],
  { context = DEFAULT_CONTEXT, range = null }: DiffOptions = {},
): DiffBlock[] {
  const index = new CodePointIndex(original);
  const bounds = range
    ? { from: index.toUnit(range.start), to: index.toUnit(range.end) }
    : { from: 0, to: original.length };
  const spans = hunks.map((hunk) => {
    const start = Math.min(index.toUnit(hunk.start), original.length);
    const end = Math.min(Math.max(index.toUnit(hunk.end), start), original.length);
    return { start, end };
  });
  const order = spans.map((_, i) => i).sort((a, b) => spans[a]!.start - spans[b]!.start);
  const blocks: DiffBlock[] = [];
  for (let rank = 0; rank < order.length; rank += 1) {
    const hunkIndex = order[rank]!;
    const hunk = hunks[hunkIndex]!;
    const span = spans[hunkIndex]!;
    const previous = rank > 0 ? spans[order[rank - 1]!]!.end : bounds.from;
    const next = rank < order.length - 1 ? spans[order[rank + 1]!]!.start : bounds.to;
    const floor = Math.max(bounds.from, Math.min(previous, span.start));
    const ceiling = Math.min(bounds.to, Math.max(next, span.end));
    const from = contextStart(original, span.start, floor, context);
    const to = contextEnd(original, span.end, ceiling, context);
    const segments: DiffSegment[] = [];
    const push = (type: DiffSegment['type'], text: string) => {
      const shown = clean(text);
      if (shown.length > 0) segments.push({ type, text: shown });
    };
    push('context', original.slice(from, span.start));
    push('removed', hunk.removed);
    push('added', hunk.added);
    push('context', original.slice(span.end, to));
    blocks.push({
      hunkIndex,
      segments,
      cutBefore: from > floor,
      cutAfter: to < ceiling,
      kind: hunk.kind ?? null,
      removedLength: hunk.removed.length,
      addedLength: hunk.added.length,
    });
  }
  return blocks;
}

/**
 * Blocks for changes whose original text is not at hand (the list endpoints leave `originalMarkdown`
 * out of a finished suggestion but keep its hunks): just the removed and the added text, with no
 * context. `only` limits it to some hunks (a partial accept's applied ones); `hunkIndex` still points
 * into the full array.
 */
export function buildHunkBlocks(hunks: readonly Hunk[], only?: readonly number[]): DiffBlock[] {
  const blocks: DiffBlock[] = [];
  hunks.forEach((hunk, hunkIndex) => {
    if (only && !only.includes(hunkIndex)) return;
    const segments: DiffSegment[] = [];
    const removed = clean(hunk.removed);
    const added = clean(hunk.added);
    if (removed) segments.push({ type: 'removed', text: removed });
    if (added) segments.push({ type: 'added', text: added });
    blocks.push({
      hunkIndex,
      segments,
      cutBefore: false,
      cutAfter: false,
      kind: hunk.kind ?? null,
      removedLength: hunk.removed.length,
      addedLength: hunk.added.length,
    });
  });
  return blocks;
}

/** What a citation marker may hold between its brackets (`[kb_a_page_3_1; web_b]`, `[@key]`). */
const MARKER_INSIDE = /^[A-Za-z0-9_.:@;, -]*$/;

/** The unclosed `[...` a text ends with, if it can be the start of a citation marker. */
function openMarker(text: string): string {
  const at = text.lastIndexOf('[');
  if (at === -1 || text.indexOf(']', at) !== -1) return '';
  return MARKER_INSIDE.test(text.slice(at + 1)) ? text.slice(at) : '';
}

/** The `...]` a text starts with, if it can be the end of a citation marker. */
function closeMarker(text: string): string {
  const at = text.indexOf(']');
  if (at === -1 || text.lastIndexOf('[', at) !== -1) return '';
  return MARKER_INSIDE.test(text.slice(0, at)) ? text.slice(0, at + 1) : '';
}

/**
 * The segments with every citation marker whole inside one of them, so it can be shown as the
 * citation it is: a change inside a marker (`[kb_a_page_3]` -> `[kb_a_page_4]`) becomes the whole
 * old marker removed and the whole new one added, and a marker cut off at the edge of the shown
 * context is left out. Text that only looks like a marker's edge is left alone.
 */
export function wholeCitations(block: DiffBlock): DiffSegment[] {
  const segments = block.segments.map((segment) => ({ ...segment }));
  for (let i = 0; i < segments.length; i += 1) {
    if (segments[i]!.type === 'context') continue;
    let end = i;
    while (end + 1 < segments.length && segments[end + 1]!.type !== 'context') end += 1;
    const before = i > 0 ? segments[i - 1]! : undefined;
    const after = end + 1 < segments.length ? segments[end + 1]! : undefined;
    const group = segments.slice(i, end + 1);
    const removed = group.find((s) => s.type === 'removed')?.text ?? '';
    const added = group.find((s) => s.type === 'added')?.text ?? '';
    const tail = before ? openMarker(before.text) : '';
    const head = after ? closeMarker(after.text) : '';
    const cites = (text: string) => findCitations(text).length > 0;
    if ((tail || head) && (cites(tail + removed + head) || cites(tail + added + head))) {
      if (before) before.text = before.text.slice(0, before.text.length - tail.length);
      if (after) after.text = after.text.slice(head.length);
      const changed: DiffSegment[] = [];
      if (tail + removed + head) changed.push({ type: 'removed', text: tail + removed + head });
      if (tail + added + head) changed.push({ type: 'added', text: tail + added + head });
      segments.splice(i, end - i + 1, ...changed);
      end = i + changed.length - 1;
    }
    i = end;
  }
  // A fragment of a key (`kb_a_page_3]`) where the shown context was cut; not a word and a bracket.
  const fragment = (text: string) => (/[_:]/.test(text) ? text : '');
  const first = segments[0];
  if (block.cutBefore && first?.type === 'context') {
    first.text = first.text.slice(fragment(closeMarker(first.text)).length);
  }
  const last = segments.at(-1);
  if (block.cutAfter && last?.type === 'context') {
    last.text = last.text.slice(0, last.text.length - fragment(openMarker(last.text)).length);
  }
  return segments.filter((segment) => segment.text.length > 0);
}
