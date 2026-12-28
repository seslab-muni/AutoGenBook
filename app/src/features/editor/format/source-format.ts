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
 * - Inline marks (bold, italic, code, inline formula, link) take their markers off when the
 *   selection is inside them (the Markdown parse of the editor says so), and put them around the
 *   selection otherwise (around each line's text of a selection over several lines); with nothing
 *   selected the markers go in with the caret between them.
 * - Headings, lists and quotes work by lines: every line the selection touches. As in the Write view,
 *   a heading is never put in a list or quote, nor a list or quote around a heading, and a heading
 *   level is one the section can have (`headingLevel`).
 * - A display formula and a table are blocks of their own lines.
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

function treeOf(state: EditorState): Tree {
  return ensureSyntaxTree(state, state.doc.length, 200) ?? syntaxTree(state);
}

/** The innermost node named one of `names` that holds `[from, to]`. */
function enclosing(
  state: EditorState,
  from: number,
  to: number,
  names: ReadonlySet<string> | string,
): SyntaxNode | null {
  const tree = treeOf(state);
  const match = (name: string) => (typeof names === 'string' ? name === names : names.has(name));
  for (const side of [1, -1] as const) {
    for (let node: SyntaxNode | null = tree.resolveInner(from, side); node; node = node.parent) {
      if (match(node.name) && node.from <= from && node.to >= to) return node;
    }
  }
  return null;
}

const inCode = (state: EditorState, range: SelectionRange) =>
  enclosing(state, range.from, range.to, CODE_NODES) !== null;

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

const HEADING = /^(#{1,6})(?:[ \t]+|$)/;
const QUOTE_PREFIX = /^(?:[ \t]{0,3}>[ \t]?)+/;
const BULLET = /^([ \t]*)([-*+])[ \t]+/;
const ORDERED = /^([ \t]*)(\d{1,9})([.)])[ \t]+/;
const FENCE = /^[ \t]{0,3}(```|~~~|\$\$)/;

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
  if (BULLET.test(rest)) return 'bullet';
  if (ORDERED.test(rest)) return 'ordered';
  return null;
}

const isQuote = (text: string) => QUOTE_PREFIX.test(text);

/** A line a block command must leave alone: a fence, or inside fenced code. */
function isCodeLine(state: EditorState, line: Line): boolean {
  return FENCE.test(line.text) || enclosing(state, line.from, line.from, CODE_NODES) !== null;
}

// ---- inline marks ----------------------------------------------------------------------------

/** The `[from, to)` pieces of `range` with text, one per line, without the spaces at their ends. */
function trimmedPieces(state: EditorState, range: SelectionRange): { from: number; to: number }[] {
  const pieces: { from: number; to: number }[] = [];
  for (const line of linesOf(state, range)) {
    const from = Math.max(range.from, line.from);
    const to = Math.min(range.to, line.to);
    const text = state.doc.sliceString(from, to);
    const lead = text.length - text.trimStart().length;
    const trail = text.length - text.trimEnd().length;
    if (from + lead < to - trail) pieces.push({ from: from + lead, to: to - trail });
  }
  return pieces;
}

/** Puts `open`/`close` around the selection (each line's text), or inserts both with the caret between. */
function wrap(state: EditorState, open: string, close: string = open): TransactionSpec {
  return state.changeByRange((range) => {
    if (range.empty) {
      return {
        changes: { from: range.from, insert: open + close },
        range: EditorSelection.cursor(range.from + open.length),
      };
    }
    const pieces = trimmedPieces(state, range);
    const changes: ChangeSpec[] = pieces.flatMap((piece) => [
      { from: piece.from, insert: open },
      { from: piece.to, insert: close },
    ]);
    const set = state.changes(changes);
    const first = pieces[0];
    const last = pieces[pieces.length - 1];
    if (!first || !last) return { range };
    return {
      changes: set,
      range: EditorSelection.range(set.mapPos(first.from, 1), set.mapPos(last.to, -1)),
    };
  });
}

/** The node's opening and closing marker ranges (its first and last child named `mark`). */
function markers(node: SyntaxNode, mark: string): [SyntaxNode, SyntaxNode] | null {
  const open = node.firstChild;
  const close = node.lastChild;
  if (!open || !close || open === close || open.name !== mark || close.name !== mark) return null;
  return [open, close];
}

function toggleInline(state: EditorState, id: InlineId): TransactionSpec | null {
  const spec = INLINE[id];
  const main = state.selection.main;
  const node = enclosing(state, main.from, main.to, spec.node);
  if (node) {
    const ends = markers(node, spec.mark);
    if (!ends) return null;
    const [open, close] = ends;
    const changes = state.changes([
      { from: open.from, to: open.to },
      { from: close.from, to: close.to },
    ]);
    return {
      changes,
      selection: EditorSelection.range(
        changes.mapPos(main.anchor, 1),
        changes.mapPos(main.head, -1),
      ),
    };
  }
  if (inCode(state, main)) return null;
  return wrap(state, spec.marker);
}

// ---- inline formula ----------------------------------------------------------------------------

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
  range: SelectionRange,
): { from: number; to: number } | null {
  const line = state.doc.lineAt(range.from);
  if (range.to > line.to) return null;
  for (const span of inlineMathSpans(line.text)) {
    const from = line.from + span.from;
    const to = line.from + span.to;
    if (from <= range.from && to >= range.to) return { from, to };
  }
  return null;
}

function toggleMath(state: EditorState): TransactionSpec | null {
  const main = state.selection.main;
  const span = inlineMathAt(state, main);
  if (span) {
    const changes = state.changes([
      { from: span.from, to: span.from + 1 },
      { from: span.to - 1, to: span.to },
    ]);
    return {
      changes,
      selection: EditorSelection.range(
        changes.mapPos(main.anchor, 1),
        changes.mapPos(main.head, -1),
      ),
    };
  }
  if (inCode(state, main)) return null;
  // (A formula is one line of a paragraph; over several lines it is a display formula.)
  if (state.doc.lineAt(main.from).number !== state.doc.lineAt(main.to).number) return null;
  return wrap(state, '$');
}

// ---- display formula -------------------------------------------------------------------------

/** The `$$` block around line `n`: its opening and closing fence lines, or null. */
function displayMathAround(state: EditorState, n: number): { open: Line; close: Line } | null {
  const isFence = (line: Line) => line.text.trim() === '$$';
  let open: Line | null = null;
  // (The fences pair up from the top of the section; a fence of code is not one.)
  for (let i = 1; i <= state.doc.lines; i += 1) {
    const line = state.doc.line(i);
    if (!isFence(line) || enclosing(state, line.from, line.from, CODE_NODES)) continue;
    if (open === null) {
      if (i > n) return null;
      open = line;
    } else {
      if (i >= n) return { open, close: line };
      open = null;
    }
  }
  return null;
}

/** A display formula written on one line (`$$x$$`), as the engine writes them. */
const ONE_LINE_DISPLAY = /^[ \t]*\$\$(.+)\$\$[ \t]*$/;

function toggleDisplayMath(state: EditorState): TransactionSpec | null {
  const main = state.selection.main;
  const headLine = state.doc.lineAt(main.head);
  const one = ONE_LINE_DISPLAY.exec(headLine.text);
  if (one && linesOf(state, main).length === 1) {
    const tex = one[1]!.trim();
    return {
      changes: { from: headLine.from, to: headLine.to, insert: tex },
      selection: EditorSelection.range(headLine.from, headLine.from + tex.length),
    };
  }
  const block = displayMathAround(state, headLine.number);
  if (block) {
    // Off: the fence lines go, the formula stays as the text of a paragraph.
    const { open, close } = block;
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
  if (inCode(state, main) || isCodeLine(state, headLine)) return null;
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
  if (inCode(state, main) || isCodeLine(state, line)) return null;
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
  // After the block the caret is in (its last line before a blank one, or the document's end),
  // a blank line between.
  let end = line;
  while (end.number < state.doc.lines) {
    const next = state.doc.line(end.number + 1);
    if (isBlank(next)) break;
    end = next;
  }
  const cell = end.to + 2 + 2;
  return {
    changes: { from: end.to, insert: `\n\n${TABLE_SKELETON}` },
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
  const lines = linesOf(state, state.selection.main).filter((line) => !isBlank(line));
  if (lines.length === 0) return null;
  // As in the Write view: only paragraphs and headings, never in a list, a quote or code.
  if (lines.some((line) => isQuote(line.text) || listOf(line.text) || isCodeLine(state, line))) {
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
    if (isCodeLine(state, line)) return null;
    const insert = kind === 'bullet' ? '- ' : '1. ';
    return {
      changes: { from: line.from, to: line.to, insert },
      selection: EditorSelection.cursor(line.from + insert.length),
    };
  }
  if (
    lines.some((line) => headingOf(unquoted(line.text).rest) !== null || isCodeLine(state, line))
  ) {
    return null;
  }
  const off = lines.every((line) => listOf(line.text) === kind);
  const changes: ChangeSpec[] = [];
  lines.forEach((line, index) => {
    const { prefix, rest } = unquoted(line.text);
    const match = BULLET.exec(rest) ?? ORDERED.exec(rest);
    const from = line.from + prefix;
    const to = from + (match ? match[0].length : 0);
    if (off) changes.push({ from, to, insert: '' });
    else {
      const indent = match ? match[1]! : '';
      const marker = kind === 'bullet' ? '- ' : `${index + 1}. `;
      changes.push({ from, to, insert: indent + marker });
    }
  });
  return { changes, selection: blockSelection(state, changes) };
}

function toggleQuote(state: EditorState): TransactionSpec | null {
  const lines = linesOf(state, state.selection.main);
  const filled = lines.filter((line) => !isBlank(line));
  if (filled.length === 0) {
    const line = lines[0]!;
    if (isCodeLine(state, line)) return null;
    return {
      changes: { from: line.from, to: line.to, insert: '> ' },
      selection: EditorSelection.cursor(line.from + 2),
    };
  }
  if (filled.some((line) => headingOf(line.text) !== null || isCodeLine(state, line))) return null;
  const off = filled.every((line) => isQuote(line.text));
  const changes: ChangeSpec[] = [];
  for (const line of lines) {
    if (off) {
      const match = /^[ \t]{0,3}>[ \t]?/.exec(line.text);
      if (match) changes.push({ from: line.from, to: line.from + match[0].length, insert: '' });
    } else {
      changes.push({ from: line.from, insert: isBlank(line) ? '>' : '> ' });
    }
  }
  return { changes, selection: blockSelection(state, changes) };
}

// ---- links and citations (asked for first) ---------------------------------------------------

/** The link around the selection, with its text's range. */
function linkAt(
  state: EditorState,
  range: SelectionRange,
): { from: number; to: number; text: string } | null {
  const node = enclosing(state, range.from, range.to, 'Link');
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
  return { from: node.from, to: node.to, text: state.doc.sliceString(open.to, close.from) };
}

/** Off: the link around the selection becomes its text. Null when the selection is in no link. */
export function unlink(state: EditorState): TransactionSpec | null {
  const main = state.selection.main;
  const link = linkAt(state, main);
  if (!link) return null;
  return {
    changes: { from: link.from, to: link.to, insert: link.text },
    selection: EditorSelection.range(link.from, link.from + link.text.length),
  };
}

/** `[selection](href)`; with nothing selected `[](href)` with the caret in the brackets. */
export function linkTo(state: EditorState, href: string): TransactionSpec {
  const main = state.selection.main;
  const text = state.doc.sliceString(main.from, main.to);
  const insert = `[${text}](${href})`;
  return {
    changes: { from: main.from, to: main.to, insert },
    selection: text
      ? EditorSelection.range(main.from + 1, main.from + 1 + text.length)
      : EditorSelection.cursor(main.from + 1),
  };
}

/**
 * A citation marker after the selection, never over it. The engine reads a marker only when it is
 * not glued to the word before it and not followed by `[` or `(` (`wysiwyg/citation-insert.ts`).
 */
export function citeAt(state: EditorState, marker: string): TransactionSpec {
  const at = state.selection.main.to;
  const before = at > 0 ? state.doc.sliceString(at - 1, at) : '';
  const after = state.doc.sliceString(at, at + 1);
  const insert = `${/[\p{L}\p{N}_\]!\\]/u.test(before) ? ' ' : ''}${marker}${/[[(]/.test(after) ? ' ' : ''}`;
  return {
    changes: { from: at, insert },
    selection: EditorSelection.cursor(at + insert.trimEnd().length),
  };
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
      return toggleInline(state, id);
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
  const code = inCode(state, main);
  for (const id of FORMAT_IDS) {
    if (id === 'editor.undo') {
      if (undoDepth(state) > 0) can.add(id);
    } else if (id === 'editor.redo') {
      if (redoDepth(state) > 0) can.add(id);
    } else if (id === 'editor.link' || id === 'editor.cite') {
      if (!code) can.add(id);
    } else if (sourceFormat(state, id, ctx) !== null) {
      can.add(id);
    }
  }
  for (const id of ['editor.bold', 'editor.italic', 'editor.code'] as const) {
    if (enclosing(state, main.from, main.to, INLINE[id].node)) active.add(id);
  }
  if (linkAt(state, main)) active.add('editor.link');
  if (inlineMathAt(state, main)) active.add('editor.math');
  const headLine = state.doc.lineAt(main.head);
  if (ONE_LINE_DISPLAY.test(headLine.text) || displayMathAround(state, headLine.number) !== null) {
    active.add('editor.displayMath');
  }
  const list = listOf(headLine.text);
  if (list === 'bullet') active.add('editor.bulletList');
  if (list === 'ordered') active.add('editor.orderedList');
  if (isQuote(headLine.text)) active.add('editor.quote');
  let heading: number | null = null;
  if (!list && !isQuote(headLine.text) && !isCodeLine(state, headLine)) {
    const level = headingOf(headLine.text);
    const first = Math.max(1, Math.floor(ctx.firstHeadingLevel));
    heading = level === null ? 0 : Math.max(1, level - first + 1);
    if (level !== null) active.add(HEADING_IDS[heading - 1] ?? 'editor.heading6');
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
