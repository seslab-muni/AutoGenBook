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
  /** Index into the suggestion's `hunks` (what `hunkIndexes` refers to): the change's first. */
  hunkIndex: number;
  /** Every hunk the change shows: more than one where hunks meet in one citation marker. */
  hunkIndexes: number[];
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

/** A backslash before `index` that is not itself escaped: the bracket there is literal text. */
function escapedAt(text: string, index: number): boolean {
  let slashes = 0;
  for (let i = index - 1; i >= 0 && text[i] === '\\'; i -= 1) slashes += 1;
  return slashes % 2 === 1;
}

/** The citation markers of `text` as UTF-16 ranges, read as the Write view reads them. */
function markerRanges(text: string): { start: number; end: number }[] {
  return findCitations(text, (index) => escapedAt(text, index)).map((match) => ({
    start: match.index,
    end: match.index + match.length,
  }));
}

/**
 * Builds one block per change of a suggestion from the API's hunks. `hunks` hold offsets in
 * Unicode code points into `original` (`original[start:end] == removed`); JavaScript strings are
 * UTF-16, so every offset goes through {@link CodePointIndex} before the text is sliced. A change
 * inside a citation marker takes the whole marker (`[kb_a_page_3]` -> `[kb_a_page_4]` is the old
 * citation removed and the new one added, each shown as the citation it is), and hunks that then
 * meet are one change (`hunkIndexes`). The context of a change stops where the neighbouring
 * change's text begins, so no text is shown twice, and never starts or ends inside a marker.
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
  const markers = markerRanges(original);
  const inside = (at: number) => markers.find((m) => m.start < at && at < m.end);
  interface Change {
    start: number;
    end: number;
    members: { hunkIndex: number; start: number; end: number; added: string }[];
  }
  const changes: Change[] = hunks.map((hunk, hunkIndex) => {
    const start = Math.min(index.toUnit(hunk.start), original.length);
    const end = Math.min(Math.max(index.toUnit(hunk.end), start), original.length);
    let from = start;
    let to = end;
    for (const m of markers) {
      const touches =
        start === end ? m.start < start && start < m.end : m.start < end && m.end > start;
      if (touches) {
        from = Math.min(from, m.start);
        to = Math.max(to, m.end);
      }
    }
    return { start: from, end: to, members: [{ hunkIndex, start, end, added: hunk.added }] };
  });
  changes.sort((a, b) => a.start - b.start || a.end - b.end);
  const merged: Change[] = [];
  for (const change of changes) {
    const last = merged.at(-1);
    const widened = (c: Change) => c.members.some((m) => m.start !== c.start || m.end !== c.end);
    if (last && change.start < last.end && (widened(last) || widened(change))) {
      last.end = Math.max(last.end, change.end);
      last.members.push(...change.members);
    } else {
      merged.push(change);
    }
  }
  const blocks: DiffBlock[] = [];
  for (let rank = 0; rank < merged.length; rank += 1) {
    const change = merged[rank]!;
    const members = [...change.members].sort((a, b) => a.start - b.start || a.end - b.end);
    let added = original.slice(change.start, members[0]!.start);
    members.forEach((member, i) => {
      added += member.added;
      const next = members[i + 1];
      added += original.slice(Math.max(member.end, change.start), next ? next.start : change.end);
    });
    const only =
      members.length === 1 && members[0]!.start === change.start && members[0]!.end === change.end;
    // A hunk as it is, unless it takes a marker around it: then the original's whole marker.
    const removed = only
      ? hunks[members[0]!.hunkIndex]!.removed
      : original.slice(change.start, change.end);
    if (only) added = members[0]!.added;
    const previous = rank > 0 ? merged[rank - 1]!.end : bounds.from;
    const next = rank < merged.length - 1 ? merged[rank + 1]!.start : bounds.to;
    const floor = Math.max(bounds.from, Math.min(previous, change.start));
    const ceiling = Math.min(bounds.to, Math.max(next, change.end));
    let from = contextStart(original, change.start, floor, context);
    let to = contextEnd(original, change.end, ceiling, context);
    const cutFrom = inside(from);
    if (cutFrom)
      from = cutFrom.start >= floor ? cutFrom.start : Math.min(cutFrom.end, change.start);
    const cutTo = inside(to);
    if (cutTo) to = cutTo.end <= ceiling ? cutTo.end : Math.max(cutTo.start, change.end);
    const segments: DiffSegment[] = [];
    const push = (type: DiffSegment['type'], text: string) => {
      const shown = clean(text);
      if (shown.length > 0) segments.push({ type, text: shown });
    };
    push('context', original.slice(from, change.start));
    push('removed', removed);
    push('added', added);
    push('context', original.slice(change.end, to));
    const first = hunks[members[0]!.hunkIndex]!;
    blocks.push({
      hunkIndex: members[0]!.hunkIndex,
      hunkIndexes: members.map((member) => member.hunkIndex).sort((a, b) => a - b),
      segments,
      cutBefore: from > floor,
      cutAfter: to < ceiling,
      kind: first.kind ?? null,
      removedLength: removed.length,
      addedLength: added.length,
    });
  }
  return blocks;
}

/** A citation key by itself (`kb_<source>_page_3_1`, `web_<id>`, `RID:...`): the engine's prefixes. */
const BARE_KEY = /^(?:kb_|web_|RID:|ref_|doi:|rw_)[A-Za-z0-9_.:/-]+$/;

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
    // A changed key arrives without its brackets (the diff is by word): shown as the citation.
    const asMarker = (text: string) => (BARE_KEY.test(text) ? `[${text}]` : text);
    const removed = asMarker(clean(hunk.removed));
    const added = asMarker(clean(hunk.added));
    if (removed) segments.push({ type: 'removed', text: removed });
    if (added) segments.push({ type: 'added', text: added });
    blocks.push({
      hunkIndex,
      hunkIndexes: [hunkIndex],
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
