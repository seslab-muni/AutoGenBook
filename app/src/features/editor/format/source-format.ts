import { isolateHistory, redo, redoDepth, undo, undoDepth } from '@codemirror/commands';
import { ensureSyntaxTree, syntaxTree } from '@codemirror/language';
import {
  EditorSelection,
  type ChangeSpec,
  type EditorState,
  type Line,
  type SelectionRange,
  type TransactionSpec,
} from '@codemirror/state';
import type { EditorView } from '@codemirror/view';

import { headingLevel } from '@/features/editor/lib/heading-level';

import {
  FORMAT_IDS,
  HEADING_IDS,
  TABLE_SKELETON,
  type FormatId,
  type FormatState,
} from './format-ids';

// (Lezer's types, through CodeMirror's: `@lezer/common` is not a dependency of its own.)
type Tree = ReturnType<typeof syntaxTree>;
type SyntaxNode = ReturnType<Tree['resolveInner']>;

/**
 * The formatting commands of the Source view (issue #487): each toggles the Markdown markers of its
 * formatting on the selection, as the Write view toggles the mark or block - the formatting toolbar,
 * the keys (`BINDINGS`, `where: 'source'`) and the command palette all run these.
 *
 * - Inline marks (bold, italic, code, inline formula) take their markers off when the selection is
 *   inside them (the editor's Markdown parse says so; over several lines: when every line's text
 *   is), and put them around the selection otherwise - around each line's text after its prefix
 *   (`#`, `>`, a list marker). With nothing selected the markers go in with the caret between them,
 *   and the same command again takes the empty pair out.
 * - Headings, lists and quotes work by lines: every line the selection touches. As in the Write view,
 *   a heading is never put in a list or quote, nor a list or quote around a heading, and a heading
 *   level is one the section can have (`headingLevel`).
 * - A display formula and a table are blocks of their own lines.
 * - What the Write view shows as an atom - a formula, a table, code - is never formatted inside:
 *   its lines are left alone by every command (`blockedLine`, `inlineBlocked`).
 *
 * Each command is a function of the state: a transaction spec, or null when it does nothing there.
 */

export interface SourceFormatContext {
  /** The document level of the section's heading 1 (7: the section has no headings). */
  firstHeadingLevel: number;
}

const INLINE = {
  'editor.bold': { node: 'StrongEmphasis', mark: 'EmphasisMark', marker: '**' },
  'editor.italic': { node: 'Emphasis', mark: 'EmphasisMark', marker: '*' },
  'editor.code': { node: 'InlineCode', mark: 'CodeMark', marker: '`' },
} as const;

type InlineId = keyof typeof INLINE;

/** Nodes in which nothing is formatting: code. */
const CODE_NODES = new Set(['FencedCode', 'CodeBlock', 'InlineCode', 'CodeText']);
/** Code that takes whole lines. */
const BLOCK_CODE = new Set(['FencedCode', 'CodeBlock']);

// ---- what a state is made of, read once per state ------------------------------------------------

interface Analysis {
  tree: Tree;
  /** Line numbers of `$$` blocks, fences included, and of one-line `$$x$$` formulas. */
  display: Set<number>;
  /** The `$$` blocks as fence line numbers. */
  blocks: { open: number; close: number }[];
}

const analyses = new WeakMap<EditorState, Analysis>();

const DISPLAY_FENCE = /^[ \t]{0,3}\$\$[ \t]*$/;
/** A display formula written on one line (`$$x$$`), as the engine writes them. */
const ONE_LINE_DISPLAY = /^[ \t]*\$\$(.+)\$\$[ \t]*$/;

/** The parse and the display formulas of `state`, worked out once (every command asks). */
function analyse(state: EditorState): Analysis {
  let found = analyses.get(state);
  if (found) return found;
  const tree = ensureSyntaxTree(state, state.doc.length, 200) ?? syntaxTree(state);
  const display = new Set<number>();
  const blocks: { open: number; close: number }[] = [];
  let open: number | null = null;
  for (let n = 1; n <= state.doc.lines; n += 1) {
    const line = state.doc.line(n);
    const inCodeNode = (pos: number) => {
      for (let node: SyntaxNode | null = tree.resolveInner(pos, 1); node; node = node.parent) {
        if (CODE_NODES.has(node.name)) return true;
      }
      return false;
    };
    if (DISPLAY_FENCE.test(line.text) && !inCodeNode(line.from)) {
      if (open === null) open = n;
      else {
        blocks.push({ open, close: n });
        for (let i = open; i <= n; i += 1) display.add(i);
        open = null;
      }
    } else if (open === null && ONE_LINE_DISPLAY.test(line.text) && !inCodeNode(line.from)) {
      display.add(n);
    }
  }
  found = { tree, display, blocks };
  analyses.set(state, found);
  return found;
}

/** The innermost node named one of `names` that holds `[from, to]`. */
function enclosing(
  state: EditorState,
  from: number,
  to: number,
  names: ReadonlySet<string> | string,
): SyntaxNode | null {
  const { tree } = analyse(state);
  const match = (name: string) => (typeof names === 'string' ? name === names : names.has(name));
  for (const side of [1, -1] as const) {
    for (let node: SyntaxNode | null = tree.resolveInner(from, side); node; node = node.parent) {
      if (match(node.name) && node.from <= from && node.to >= to) return node;
    }
  }
  return null;
}

const inCode = (state: EditorState, from: number, to: number) =>
  enclosing(state, from, to, CODE_NODES) !== null;

/** The lines `range` touches (a selection ending at a line's start does not touch that line). */
function linesOf(state: EditorState, range: SelectionRange): Line[] {
  const first = state.doc.lineAt(range.from);
  const endPos =
    range.to > range.from && state.doc.lineAt(range.to).from === range.to ? range.to - 1 : range.to;
  const last = state.doc.lineAt(Math.max(range.from, endPos));
  const lines: Line[] = [];
  for (let n = first.number; n <= last.number; n += 1) lines.push(state.doc.line(n));
  return lines;
}

const isBlank = (line: Line) => line.text.trim() === '';

// ---- line syntax -----------------------------------------------------------------------------

const HEADING = /^ {0,3}(#{1,6})(?:[ \t]+|$)/;
const QUOTE_PREFIX = /^(?:[ \t]{0,3}>[ \t]?)+/;
const BULLET = /^([ \t]*)([-*+])[ \t]+/;
const ORDERED = /^([ \t]*)(\d{1,9})([.)])[ \t]+/;
const FENCE = /^[ \t]{0,3}(```|~~~)/;
/** A setext underline or a rule: a line of `=`, `-`, `*` or `_` only. */
const RULE = /^[ \t]{0,3}(?:=+|(?:[-*_][ \t]*){3,})[ \t]*$/;
const TABLE_ROW = /^[ \t]{0,3}\|/;

/** The line without its quote markers, and how long they are. */
function unquoted(text: string): { prefix: number; rest: string } {
  const match = QUOTE_PREFIX.exec(text);
  const prefix = match ? match[0].length : 0;
  return { prefix, rest: text.slice(prefix) };
}

function headingOf(text: string): number | null {
  const match = HEADING.exec(text);
  return match ? match[1]!.length : null;
}

function listOf(text: string): 'bullet' | 'ordered' | null {
  const { rest } = unquoted(text);
  if (RULE.test(rest)) return null;
  if (BULLET.test(rest)) return 'bullet';
  if (ORDERED.test(rest)) return 'ordered';
  return null;
}

const isQuote = (text: string) => QUOTE_PREFIX.test(text);

/** How long a line's prefix is: its quote markers, then a list marker or a heading's `#`s. */
function prefixLength(text: string): number {
  const { prefix, rest } = unquoted(text);
  const marker = HEADING.exec(rest) ?? BULLET.exec(rest) ?? ORDERED.exec(rest);
  return prefix + (marker ? marker[0].length : 0);
}

/**
 * A line no command formats: a code fence or a line of code, a line of a display formula (its
 * fences too), a table row, a rule or a setext underline - what the Write view shows as an atom.
 */
function blockedLine(state: EditorState, line: Line): boolean {
  return (
    FENCE.test(line.text) ||
    RULE.test(line.text) ||
    TABLE_ROW.test(line.text) ||
    analyse(state).display.has(line.number) ||
    enclosing(state, line.from, line.from, BLOCK_CODE) !== null ||
    setextText(state, line)
  );
}

/** The text line of a setext heading (a line of `=` or `-` right under it). */
function setextText(state: EditorState, line: Line): boolean {
  if (isBlank(line) || line.number >= state.doc.lines) return false;
  return /^[ \t]{0,3}(?:=+|-+)[ \t]*$/.test(state.doc.line(line.number + 1).text);
}

// ---- inline marks ----------------------------------------------------------------------------

/** `$...$` spans of a line (not `$$`), as offsets in it; `\$` is a dollar sign, not a delimiter. */
function inlineMathSpans(text: string): { from: number; to: number }[] {
  const spans: { from: number; to: number }[] = [];
  const re = /(?<![\\$])\$(?!\$)((?:\\.|[^$\\])+?)(?<!\\)\$(?!\$)/g;
  for (let match = re.exec(text); match; match = re.exec(text)) {
    spans.push({ from: match.index, to: match.index + match[0].length });
  }
  return spans;
}

function inlineMathAt(
  state: EditorState,
  from: number,
  to: number,
): { from: number; to: number } | null {
  const line = state.doc.lineAt(from);
  if (to > line.to) return null;
  for (const span of inlineMathSpans(line.text)) {
    const a = line.from + span.from;
    const b = line.from + span.to;
    if (a <= from && b >= to) return { from: a, to: b };
  }
  return null;
}

/** Whether `[from, to]` is inside a citation (`[kb_...]`) or a figure reference (`[fig:...]`). */
function inMarker(state: EditorState, from: number, to: number): boolean {
  const line = state.doc.lineAt(from);
  if (to > line.to) return false;
  const re = /\[(?:kb_|fig:)[^\]\n]*\]/g;
  for (let match = re.exec(line.text); match; match = re.exec(line.text)) {
    const a = line.from + match.index;
    if (a < from && a + match[0].length > to) return true;
  }
  return false;
}

/** Text in which no mark goes: code, a formula, a citation or a figure reference (atoms in Write). */
const inlineBlocked = (state: EditorState, from: number, to: number) =>
  inCode(state, from, to) || inlineMathAt(state, from, to) !== null || inMarker(state, from, to);

interface Piece {
  from: number;
  to: number;
}

/** The pieces of `range` a mark takes: per line, after the line's prefix, without the spaces at their ends. */
function pieces(state: EditorState, range: SelectionRange): Piece[] {
  const out: Piece[] = [];
  for (const line of linesOf(state, range)) {
    if (blockedLine(state, line)) continue;
    const from = Math.max(range.from, line.from + prefixLength(line.text));
    const to = Math.min(range.to, line.to);
    if (from >= to) continue;
    const text = state.doc.sliceString(from, to);
    const lead = text.length - text.trimStart().length;
    const trail = text.length - text.trimEnd().length;
    if (from + lead < to - trail) out.push({ from: from + lead, to: to - trail });
  }
  return out;
}

/** A mark's two ends around a piece of text: where its opening and closing markers are. */
type Ends = [Piece, Piece];

/** The node's opening and closing marker ranges (its first and last child named `mark`). */
function markerEnds(node: SyntaxNode, mark: string): Ends | null {
  const open = node.firstChild;
  const close = node.lastChild;
  if (!open || !close || open === close || open.name !== mark || close.name !== mark) return null;
  return [
    { from: open.from, to: open.to },
    { from: close.from, to: close.to },
  ];
}

/** A toggled mark: how to find its ends around `[from, to]`, and its marker. */
interface MarkSpec {
  marker: string;
  endsAround: (state: EditorState, from: number, to: number) => Ends | null;
  /** The text cannot take it (a backtick in code, a dollar in a formula). */
  refuses?: (text: string) => boolean;
}

function inlineSpec(id: InlineId): MarkSpec {
  const spec = INLINE[id];
  return {
    marker: spec.marker,
    endsAround: (state, from, to) => {
      const node = enclosing(state, from, to, spec.node);
      return node ? markerEnds(node, spec.mark) : null;
    },
    // (A delimiter inside would end the mark early.)
    refuses: (text: string) => text.includes(id === 'editor.code' ? '`' : '*'),
  };
}

const MATH_SPEC: MarkSpec = {
  marker: '$',
  endsAround: (state, from, to) => {
    const span = inlineMathAt(state, from, to);
    return span
      ? [
          { from: span.from, to: span.from + 1 },
          { from: span.to - 1, to: span.to },
        ]
      : null;
  },
  refuses: (text) => text.includes('$'),
};

/** Whether the caret sits in an empty pair of `marker` (`**‸**`), not in a longer run of it. */
function inEmptyPair(state: EditorState, pos: number, marker: string): boolean {
  const n = marker.length;
  const doc = state.doc;
  if (pos < n || pos + n > doc.length) return false;
  if (doc.sliceString(pos - n, pos) !== marker || doc.sliceString(pos, pos + n) !== marker) {
    return false;
  }
  const c = marker[0]!;
  return doc.sliceString(pos - n - 1, pos - n) !== c && doc.sliceString(pos + n, pos + n + 1) !== c;
}

function removeEnds(state: EditorState, ends: readonly Ends[]): TransactionSpec {
  const unique = new Map<number, Ends>();
  for (const pair of ends) unique.set(pair[0].from, pair);
  const changes = state.changes(
    [...unique.values()].flatMap(([open, close]) => [
      { from: open.from, to: open.to },
      { from: close.from, to: close.to },
    ]),
  );
  const main = state.selection.main;
  return {
    changes,
    selection: EditorSelection.range(changes.mapPos(main.anchor, 1), changes.mapPos(main.head, -1)),
  };
}

function toggleMark(state: EditorState, spec: MarkSpec): TransactionSpec | null {
  const main = state.selection.main;
  const { marker } = spec;
  if (main.empty) {
    const pos = main.head;
    if (inEmptyPair(state, pos, marker)) {
      return {
        changes: { from: pos - marker.length, to: pos + marker.length },
        selection: EditorSelection.cursor(pos - marker.length),
      };
    }
    const around = spec.endsAround(state, pos, pos);
    if (around) return removeEnds(state, [around]);
    const line = state.doc.lineAt(pos);
    if (blockedLine(state, line) || inlineBlocked(state, pos, pos)) return null;
    // (A lone `$$` on a line would be a display formula's fence: a placeholder to type over.)
    if (marker === '$' && isBlank(line)) {
      return {
        changes: { from: pos, insert: '$x$' },
        selection: EditorSelection.range(pos + 1, pos + 2),
      };
    }
    return {
      changes: { from: pos, insert: marker + marker },
      selection: EditorSelection.cursor(pos + marker.length),
    };
  }
  const whole = spec.endsAround(state, main.from, main.to);
  if (whole) return removeEnds(state, [whole]);
  const parts = pieces(state, main);
  if (parts.length === 0) return null;
  const ends = parts.map((part) => spec.endsAround(state, part.from, part.to));
  if (ends.every((pair): pair is Ends => pair !== null)) return removeEnds(state, ends);
  // On: only the lines that do not have the mark yet.
  const bare = parts.filter((_, index) => ends[index] === null);
  if (
    bare.some(
      (part) =>
        inlineBlocked(state, part.from, part.to) ||
        spec.refuses?.(state.doc.sliceString(part.from, part.to)),
    )
  ) {
    return null;
  }
  const changes = state.changes(
    bare.flatMap((part) => [
      { from: part.from, insert: marker },
      { from: part.to, insert: marker },
    ]),
  );
  return {
    changes,
    selection: EditorSelection.range(
      changes.mapPos(parts[0]!.from, 1),
      changes.mapPos(parts[parts.length - 1]!.to, -1),
    ),
  };
}

/** Whether the selection is in the mark (every line's text of a selection over several lines). */
function markActive(state: EditorState, spec: MarkSpec): boolean {
  const main = state.selection.main;
  if (spec.endsAround(state, main.from, main.to)) return true;
  if (main.empty) return false;
  const parts = pieces(state, main);
  return parts.length > 0 && parts.every((part) => spec.endsAround(state, part.from, part.to));
}

function toggleMath(state: EditorState): TransactionSpec | null {
  const main = state.selection.main;
  // (A formula is one line of a paragraph; over several lines it is a display formula.)
  if (!main.empty && state.doc.lineAt(main.from).number !== state.doc.lineAt(main.to).number) {
    return null;
  }
  return toggleMark(state, MATH_SPEC);
}

// ---- display formula -------------------------------------------------------------------------

function toggleDisplayMath(state: EditorState): TransactionSpec | null {
  const main = state.selection.main;
  const headLine = state.doc.lineAt(main.head);
  const one = ONE_LINE_DISPLAY.exec(headLine.text);
  const { blocks } = analyse(state);
  if (one && linesOf(state, main).length === 1 && analyse(state).display.has(headLine.number)) {
    const tex = one[1]!.trim();
    return {
      changes: { from: headLine.from, to: headLine.to, insert: tex },
      selection: EditorSelection.range(headLine.from, headLine.from + tex.length),
    };
  }
  const block = blocks.find((b) => b.open <= headLine.number && b.close >= headLine.number);
  if (block) {
    // Off: the fence lines go, the formula stays as the text of a paragraph.
    const open = state.doc.line(block.open);
    const close = state.doc.line(block.close);
    const changes = state.changes([
      { from: open.from, to: Math.min(open.to + 1, state.doc.length) },
      { from: Math.max(close.from - 1, 0), to: close.to },
    ]);
    return {
      changes,
      selection: EditorSelection.range(
        changes.mapPos(main.anchor, 1),
        changes.mapPos(main.head, -1),
      ),
    };
  }
  const lines = linesOf(state, main);
  // As in the Write view: a formula block is top-level - not in a list, a quote or a heading, not
  // over a paragraph break, not in code or a table.
  if (
    lines.some(
      (line) =>
        blockedLine(state, line) ||
        (!isBlank(line) && prefixLength(line.text) > 0) ||
        (!main.empty && isBlank(line)),
    ) ||
    inlineBlocked(state, main.from, main.to)
  ) {
    return null;
  }
  const startLine = state.doc.lineAt(main.from);
  const endLine = state.doc.lineAt(main.to);
  const text = state.doc.sliceString(main.from, main.to).trim();
  // The fences on lines of their own: text before or after the selection on its line stays there.
  const before = main.from > startLine.from ? '\n' : '';
  const after = main.to < endLine.to ? '\n' : '';
  const insert = `${before}$$\n${text}\n$$${after}`;
  const bodyFrom = main.from + before.length + 3;
  return {
    changes: { from: main.from, to: main.to, insert },
    selection: EditorSelection.range(bodyFrom, bodyFrom + text.length),
  };
}

// ---- table -----------------------------------------------------------------------------------

/** A table after the paragraph the caret is in (on the caret's line when it is empty), its first cell selected. */
function insertTable(state: EditorState): TransactionSpec | null {
  const main = state.selection.main;
  const line = state.doc.lineAt(main.head);
  if (blockedLine(state, line) || inlineBlocked(state, main.from, main.to)) return null;
  if (isBlank(line)) {
    const prev = line.number > 1 ? state.doc.line(line.number - 1) : null;
    const next = line.number < state.doc.lines ? state.doc.line(line.number + 1) : null;
    const lead = prev && !isBlank(prev) ? '\n' : '';
    const trail = next && !isBlank(next) ? '\n' : '';
    const insert = `${lead}${TABLE_SKELETON}${trail}`;
    const cell = line.from + lead.length + 2;
    return {
      changes: { from: line.from, to: line.to, insert },
      selection: EditorSelection.range(cell, cell + 'Column'.length),
    };
  }
  // After the block the caret is in (its last line before a blank line, a fence, a formula or a
  // table, or the document's end), a blank line between.
  let end = line;
  while (end.number < state.doc.lines) {
    const next = state.doc.line(end.number + 1);
    if (isBlank(next) || blockedLine(state, next)) break;
    end = next;
  }
  const after = end.number < state.doc.lines ? state.doc.line(end.number + 1) : null;
  const trail = after && !isBlank(after) ? '\n' : '';
  const cell = end.to + 2 + 2;
  return {
    changes: { from: end.to, insert: `\n\n${TABLE_SKELETON}${trail}` },
    selection: EditorSelection.range(cell, cell + 'Column'.length),
  };
}

// ---- headings, lists, quotes -------------------------------------------------------------------

/**
 * The selection after a change of line prefixes: a selection keeps the whole of its lines (a prefix
 * put at its start goes inside it, so the next toggle sees the same lines), a caret stays after
 * the prefix.
 */
function blockSelection(state: EditorState, changes: readonly ChangeSpec[]): EditorSelection {
  const set = state.changes(changes);
  const { anchor, head, empty } = state.selection.main;
  if (empty) return EditorSelection.single(set.mapPos(head, 1));
  const forward = head >= anchor;
  return EditorSelection.single(
    set.mapPos(anchor, forward ? -1 : 1),
    set.mapPos(head, forward ? 1 : -1),
  );
}

function toggleHeading(
  state: EditorState,
  n: number,
  ctx: SourceFormatContext,
): TransactionSpec | null {
  const level = n === 0 ? null : headingLevel(() => ctx.firstHeadingLevel, n);
  if (n !== 0 && level === null) return null;
  const touched = linesOf(state, state.selection.main);
  const lines = touched.filter((line) => !isBlank(line));
  if (lines.length === 0) {
    // An empty line: the heading's marker, ready to type after (the Write view's empty heading).
    const line = touched[0]!;
    if (level === null || blockedLine(state, line)) return null;
    const insert = `${'#'.repeat(level)} `;
    return {
      changes: { from: line.from, to: line.to, insert },
      selection: EditorSelection.cursor(line.from + insert.length),
    };
  }
  // As in the Write view: only paragraphs and headings, never in a list, a quote, code, a formula
  // or a table.
  if (lines.some((line) => isQuote(line.text) || listOf(line.text) || blockedLine(state, line))) {
    return null;
  }
  const off = level === null || lines.every((line) => headingOf(line.text) === level);
  const changes: ChangeSpec[] = [];
  for (const line of lines) {
    const match = HEADING.exec(line.text);
    const current = match ? match[1]!.length : null;
    const target = off ? null : level;
    if (current === target) continue;
    const prefixEnd = line.from + (match ? match[0].length : 0);
    changes.push({
      from: line.from,
      to: prefixEnd,
      insert: target ? `${'#'.repeat(target)} ` : '',
    });
  }
  if (changes.length === 0) return null;
  return { changes, selection: blockSelection(state, changes) };
}

function toggleList(state: EditorState, kind: 'bullet' | 'ordered'): TransactionSpec | null {
  const lines = linesOf(state, state.selection.main).filter((line) => !isBlank(line));
  if (lines.length === 0) {
    // An empty line: the marker, ready to type after.
    const line = state.doc.lineAt(state.selection.main.head);
    if (blockedLine(state, line)) return null;
    const insert = kind === 'bullet' ? '- ' : '1. ';
    return {
      changes: { from: line.from, to: line.to, insert },
      selection: EditorSelection.cursor(line.from + insert.length),
    };
  }
  if (
    lines.some((line) => headingOf(unquoted(line.text).rest) !== null || blockedLine(state, line))
  ) {
    return null;
  }
  const off = lines.every((line) => listOf(line.text) === kind);
  const changes: ChangeSpec[] = [];
  // Numbered per level of nesting (by indentation), from 1.
  const counters = new Map<number, number>();
  for (const line of lines) {
    const { prefix, rest } = unquoted(line.text);
    const match = BULLET.exec(rest) ?? ORDERED.exec(rest);
    const from = line.from + prefix;
    const to = from + (match ? match[0].length : 0);
    if (off) {
      changes.push({ from, to, insert: '' });
      continue;
    }
    const indent = match ? match[1]! : '';
    for (const depth of [...counters.keys()]) if (depth > indent.length) counters.delete(depth);
    const number = (counters.get(indent.length) ?? 0) + 1;
    counters.set(indent.length, number);
    changes.push({ from, to, insert: indent + (kind === 'bullet' ? '- ' : `${number}. `) });
  }
  return { changes, selection: blockSelection(state, changes) };
}

function toggleQuote(state: EditorState): TransactionSpec | null {
  const lines = linesOf(state, state.selection.main);
  const filled = lines.filter((line) => !isBlank(line));
  if (filled.length === 0) {
    const line = lines[0]!;
    if (blockedLine(state, line)) return null;
    return {
      changes: { from: line.from, to: line.to, insert: '> ' },
      selection: EditorSelection.cursor(line.from + 2),
    };
  }
  if (
    filled.some((line) => headingOf(unquoted(line.text).rest) !== null || blockedLine(state, line))
  ) {
    return null;
  }
  // Off when the selection starts in a quote: lines after a quoted one without a blank line between
  // are the quote's own (Markdown's lazy continuation), so they are not quoted again.
  const off = isQuote(filled[0]!.text);
  const changes: ChangeSpec[] = [];
  for (const line of lines) {
    if (off) {
      const match = /^[ \t]{0,3}>[ \t]?/.exec(line.text);
      if (match) changes.push({ from: line.from, to: line.from + match[0].length, insert: '' });
    } else {
      changes.push({ from: line.from, insert: isBlank(line) ? '>' : '> ' });
    }
  }
  if (changes.length === 0) return null;
  return { changes, selection: blockSelection(state, changes) };
}

// ---- links and citations (asked for first) ---------------------------------------------------

/** The link around `[from, to]`: its whole range, its text and its address's range. */
export function linkAt(
  state: EditorState,
  from: number,
  to: number,
): {
  from: number;
  to: number;
  text: string;
  href: string;
  hrefFrom: number;
  hrefTo: number;
  hasUrl: boolean;
} | null {
  const node = enclosing(state, from, to, 'Link');
  if (!node) return null;
  const open = node.firstChild;
  let close: SyntaxNode | null = open?.nextSibling ?? null;
  while (
    close &&
    !(close.name === 'LinkMark' && state.doc.sliceString(close.from, close.to) === ']')
  ) {
    close = close.nextSibling;
  }
  if (!open || !close || open.name !== 'LinkMark') return null;
  // A bare `[...]` is no link here: it is a citation (`[kb_...]`) or a figure reference
  // (`[fig:...]`), which the parser reads as a shortcut reference.
  if (!/^[[(]/.test(state.doc.sliceString(close.to, close.to + 1))) return null;
  let url: SyntaxNode | null = close.nextSibling;
  while (url && url.name !== 'URL') url = url.nextSibling;
  return {
    from: node.from,
    to: node.to,
    text: state.doc.sliceString(open.to, close.from),
    href: url ? state.doc.sliceString(url.from, url.to).replace(/^<|>$/g, '') : '',
    hrefFrom: url?.from ?? close.to,
    hrefTo: url?.to ?? close.to,
    hasUrl: url !== null,
  };
}

/**
 * An address as a Markdown link destination: in angle brackets when it holds a space or a
 * parenthesis (which would end it), with `<` and `>` percent-encoded.
 */
export function linkDestination(href: string): string {
  const safe = href.replace(/</g, '%3C').replace(/>/g, '%3E');
  return /[\s()]/.test(safe) ? `<${safe}>` : safe;
}

/** The link around the selection's start `at`: removed (`href` empty) or pointed at `href`. */
export function relink(state: EditorState, at: number, href: string): TransactionSpec | null {
  const link = linkAt(state, at, at);
  if (!link) return null;
  if (href === '') {
    return {
      changes: { from: link.from, to: link.to, insert: link.text },
      selection: EditorSelection.range(link.from, link.from + link.text.length),
    };
  }
  // A reference link (`[text][ref]`) or an empty `[text]()`: an inline address in its place.
  if (!link.hasUrl) {
    return { changes: { from: link.hrefFrom, to: link.to, insert: `(${linkDestination(href)})` } };
  }
  return { changes: { from: link.hrefFrom, to: link.hrefTo, insert: linkDestination(href) } };
}

/**
 * `[text](href)` over `[from, to)`; with nothing there the address is the link's text, as in the
 * Write view.
 */
export function linkTo(
  state: EditorState,
  from: number,
  to: number,
  href: string,
): TransactionSpec {
  const text = from < to ? state.doc.sliceString(from, to) : href;
  const insert = `[${text}](${linkDestination(href)})`;
  return {
    changes: { from, to, insert },
    selection: EditorSelection.range(from + 1, from + 1 + text.length),
  };
}

/**
 * A citation marker at `at` (after the selection, never over it). The engine reads a marker only
 * when it is not glued to the word before it and not followed by `[` or `(`
 * (`wysiwyg/citation-insert.ts`).
 */
export function citeAt(state: EditorState, at: number, marker: string): TransactionSpec {
  const before = at > 0 ? state.doc.sliceString(at - 1, at) : '';
  const after = state.doc.sliceString(at, at + 1);
  const insert = `${/[\p{L}\p{N}_\]!\\]/u.test(before) ? ' ' : ''}${marker}${/[[(]/.test(after) ? ' ' : ''}`;
  return {
    changes: { from: at, insert },
    selection: EditorSelection.cursor(at + insert.trimEnd().length),
  };
}

/** Whether a link or a citation can go at the selection (not in code, a formula or a table). */
export function canInsertInline(state: EditorState): boolean {
  const main = state.selection.main;
  return (
    !inlineBlocked(state, main.from, main.to) &&
    !linesOf(state, main).some((line) => blockedLine(state, line))
  );
}

// ---- the table of commands -------------------------------------------------------------------

/** Commands that change the text at once (not link and cite, which ask first; not undo/redo). */
export function sourceFormat(
  state: EditorState,
  id: FormatId,
  ctx: SourceFormatContext,
): TransactionSpec | null {
  switch (id) {
    case 'editor.bold':
    case 'editor.italic':
    case 'editor.code':
      return toggleMark(state, inlineSpec(id));
    case 'editor.math':
      return toggleMath(state);
    case 'editor.displayMath':
      return toggleDisplayMath(state);
    case 'editor.table':
      return insertTable(state);
    case 'editor.paragraph':
      return toggleHeading(state, 0, ctx);
    case 'editor.bulletList':
      return toggleList(state, 'bullet');
    case 'editor.orderedList':
      return toggleList(state, 'ordered');
    case 'editor.quote':
      return toggleQuote(state);
    default: {
      const n = (HEADING_IDS as readonly string[]).indexOf(id);
      return n >= 0 ? toggleHeading(state, n + 1, ctx) : null;
    }
  }
}

/** What the toolbar shows for the Source view's selection. */
export function sourceFormatState(state: EditorState, ctx: SourceFormatContext): FormatState {
  const main = state.selection.main;
  const can = new Set<FormatId>();
  const active = new Set<FormatId>();
  const inlineOk = canInsertInline(state);
  for (const id of FORMAT_IDS) {
    if (id === 'editor.undo') {
      if (undoDepth(state) > 0) can.add(id);
    } else if (id === 'editor.redo') {
      if (redoDepth(state) > 0) can.add(id);
    } else if (id === 'editor.link') {
      if (inlineOk || linkAt(state, main.from, main.from)) can.add(id);
    } else if (id === 'editor.cite') {
      if (inlineOk) can.add(id);
    } else if (sourceFormat(state, id, ctx) !== null) {
      can.add(id);
    }
  }
  for (const id of ['editor.bold', 'editor.italic', 'editor.code'] as const) {
    if (markActive(state, inlineSpec(id))) active.add(id);
  }
  if (linkAt(state, main.from, main.to)) active.add('editor.link');
  if (markActive(state, MATH_SPEC)) active.add('editor.math');
  const headLine = state.doc.lineAt(main.head);
  const { blocks, display } = analyse(state);
  if (
    display.has(headLine.number) ||
    blocks.some((b) => b.open <= headLine.number && b.close >= headLine.number)
  ) {
    active.add('editor.displayMath');
  }
  const list = listOf(headLine.text);
  if (list === 'bullet') active.add('editor.bulletList');
  if (list === 'ordered') active.add('editor.orderedList');
  if (isQuote(headLine.text)) active.add('editor.quote');
  let heading: number | null = null;
  if (!list && !isQuote(headLine.text) && !blockedLine(state, headLine)) {
    const level = headingOf(headLine.text);
    const first = Math.max(1, Math.floor(ctx.firstHeadingLevel));
    // (A heading above the section's levels is none of its headings: it shows as text, and a
    // heading level makes it one of the section's.)
    heading = level === null || level < first ? 0 : level - first + 1;
    if (heading > 0) active.add(HEADING_IDS[heading - 1] ?? 'editor.heading6');
  }
  return { can, active, heading };
}

/**
 * How a formatting change is dispatched: an undo step of its own (as in the Write view), never
 * joined to the typing before or after it.
 */
export const FORMAT_EVENT = {
  userEvent: 'input.format',
  annotations: isolateHistory.of('full'),
} as const;

/** Runs an immediate command on a view; false when it does nothing there. */
export function runSourceFormat(view: EditorView, id: FormatId, ctx: SourceFormatContext): boolean {
  if (view.state.readOnly) return false;
  if (id === 'editor.undo') return undo(view);
  if (id === 'editor.redo') return redo(view);
  const spec = sourceFormat(view.state, id, ctx);
  if (!spec) return false;
  view.dispatch({ ...spec, ...FORMAT_EVENT, scrollIntoView: true });
  return true;
}
