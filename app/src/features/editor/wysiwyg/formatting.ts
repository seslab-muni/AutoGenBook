import { closeHistory } from 'prosemirror-history';
import { InputRule } from 'prosemirror-inputrules';
import type { Attrs, NodeType, Node as PMNode, ResolvedPos } from 'prosemirror-model';
import { liftListItem, wrapInList } from 'prosemirror-schema-list';
import type { Command, EditorState, Transaction } from 'prosemirror-state';
import { canJoin, findWrapping, liftTarget } from 'prosemirror-transform';

import { schema } from './schema';

/**
 * Block formatting of the Write view: headings, lists and quotes, typed as Markdown or set with a
 * shortcut. Only what the export (engine Markdown -> pandoc -> LaTeX) turns into the same structure:
 *
 * - A heading is a top-level block. The assembled document gives a section of outline level `L` the
 *   heading `#` x (L+1), and its body's own headings come below it (`engine/assemble/markdown.py`,
 *   `normalize_body`), so the body's levels are relative: heading 1 is the first level below the
 *   section (`firstLevel`), heading 2 the next, capped at 6; a section at the bottom has none.
 * - Lists and quotes wrap paragraphs (and each other), never headings.
 */

const { nodes } = schema;

/** The section's first heading level (7 or more: the section can have no headings). */
export type FirstHeadingLevel = () => number;

/** The document level of the section's heading `n` (1..6), or null when there is none. */
export function headingLevel(firstLevel: FirstHeadingLevel, n: number): number | null {
  const first = Math.max(1, Math.floor(firstLevel()));
  return first > 6 ? null : Math.min(6, first + n - 1);
}

const isList = (node: PMNode) =>
  node.type === nodes['bullet_list'] || node.type === nodes['ordered_list'];

/** A shortcut's change is one step of its own in the undo history. */
const step = (dispatch: ((tr: Transaction) => void) | undefined, tr: Transaction) => {
  dispatch?.(closeHistory(tr).scrollIntoView());
};

/** The top-level textblocks the selection touches, with their positions. */
function topTextblocks(state: EditorState): { node: PMNode; pos: number }[] {
  const { from, to } = state.selection;
  const out: { node: PMNode; pos: number }[] = [];
  // (Only the document's children: the callback never descends.)
  state.doc.nodesBetween(from, to, (node, pos) => {
    if (node.isTextblock) out.push({ node, pos });
    return false;
  });
  return out;
}

/**
 * Heading `n` (1..6) on the selected top-level paragraphs and headings, or back to paragraphs when
 * they all are that heading already; `n = 0` makes them paragraphs. False (nothing done) when the
 * selection has no such block, is in a list or quote, or the section can have no heading.
 */
export function toggleHeading(n: number, firstLevel: FirstHeadingLevel): Command {
  return (state, dispatch) => {
    const { $from, $to } = state.selection;
    if ($from.depth > 1 || $to.depth > 1) return false;
    const blocks = topTextblocks(state).filter(
      ({ node }) => node.type === nodes['paragraph'] || node.type === nodes['heading'],
    );
    if (blocks.length === 0) return false;
    const level = n === 0 ? null : headingLevel(firstLevel, n);
    if (n !== 0 && level === null) return false;
    // (All of them that heading already: the shortcut takes it off.)
    const off =
      level === null ||
      blocks.every(({ node }) => node.type === nodes['heading'] && node.attrs['level'] === level);
    const isTarget = (node: PMNode) =>
      off
        ? node.type === nodes['paragraph']
        : node.type === nodes['heading'] && node.attrs['level'] === level;
    const changed = blocks.filter(({ node }) => !isTarget(node));
    if (changed.length === 0) return false;
    if (dispatch) {
      const tr = state.tr;
      for (const { pos } of changed) {
        if (off) tr.setNodeMarkup(pos, nodes['paragraph']);
        else tr.setNodeMarkup(pos, nodes['heading'], { level, setext: false });
      }
      step(dispatch, tr);
    }
    return true;
  };
}

/** Whether the range `$from..$to` holds a heading (which no list or quote may take). */
function holdsHeading(doc: PMNode, from: number, to: number): boolean {
  let found = false;
  doc.nodesBetween(from, to, (node) => {
    if (node.type === nodes['heading']) found = true;
    return !found && !node.isTextblock;
  });
  return found;
}

/**
 * Joins the list of `type` around the selection with lists of that type right before and after it:
 * a list made next to one of its kind continues it, as the typed `1. ` does.
 */
function joinNeighbours(tr: Transaction, type: NodeType): Transaction {
  const $pos = tr.selection.$from;
  for (let depth = $pos.depth; depth > 0; depth -= 1) {
    if ($pos.node(depth).type !== type) continue;
    const before = $pos.before(depth);
    const after = $pos.after(depth);
    // (After first: the position before the list does not move.)
    if (tr.doc.resolve(after).nodeAfter?.type === type && canJoin(tr.doc, after)) tr.join(after);
    if (tr.doc.resolve(before).nodeBefore?.type === type && canJoin(tr.doc, before)) tr.join(before);
    break;
  }
  return tr;
}

/**
 * A list of `type` around the selection: the items leave the list when it is that list already
 * (one level, as Shift+Tab), the list changes kind when it is the other one, and the selected
 * paragraphs become a list otherwise; a list that ends up next to one of its kind joins it.
 */
export function toggleList(type: NodeType, attrs: Attrs): Command {
  return (state, dispatch) => {
    const { $from, $to } = state.selection;
    const range = $from.blockRange($to, isList);
    if (range) {
      const list = range.parent;
      if (list.type === type) {
        return liftListItem(nodes['list_item']!)(
          state,
          dispatch && ((tr) => step(dispatch, tr)),
        );
      }
      if (dispatch) {
        const pos = range.$from.before(range.depth);
        const tr = state.tr.setNodeMarkup(pos, type, { ...attrs, tight: list.attrs['tight'] });
        step(dispatch, joinNeighbours(tr, type));
      }
      return true;
    }
    if (holdsHeading(state.doc, $from.pos, $to.pos)) return false;
    return wrapInList(type, attrs)(
      state,
      dispatch && ((tr) => step(dispatch, joinNeighbours(tr, type))),
    );
  };
}

/** The innermost quote around the selection's blocks, as the range of its children. */
function quoteRange($from: ResolvedPos, $to: ResolvedPos) {
  return $from.blockRange($to, (node) => node.type === nodes['blockquote']);
}

/** A block quote around the selected blocks, or out of the quote they are in. */
export const toggleQuote: Command = (state, dispatch) => {
  const { $from, $to } = state.selection;
  const quoted = quoteRange($from, $to);
  if (quoted) {
    const target = liftTarget(quoted);
    if (target === null) return false;
    if (dispatch) step(dispatch, state.tr.lift(quoted, target));
    return true;
  }
  const range = $from.blockRange($to);
  if (!range || holdsHeading(state.doc, $from.pos, $to.pos)) return false;
  const wrapping = findWrapping(range, nodes['blockquote']!);
  if (!wrapping) return false;
  if (dispatch) step(dispatch, state.tr.wrap(range, wrapping));
  return true;
};

// ---- input rules ----------------------------------------------------------------------------

/** `#`..`######` and a space at the start of a top-level paragraph: that heading, relative to the section. */
export function headingRule(firstLevel: FirstHeadingLevel): InputRule {
  return new InputRule(/^(#{1,6})\s$/, (state, match, start, end) => {
    const $start = state.doc.resolve(start);
    if ($start.depth !== 1 || $start.parent.type !== nodes['paragraph']) return null;
    const level = headingLevel(firstLevel, match[1]!.length);
    if (level === null) return null;
    return state.tr
      .delete(start, end)
      .setNodeMarkup($start.before(), nodes['heading'], { level, setext: false });
  });
}

/**
 * A list or quote marker typed at the start of a paragraph wraps it (as ProseMirror's
 * `wrappingInputRule`, but never a heading or a code block), joining a list of the same kind
 * right before it when `join` says so.
 */
export function wrappingRule(
  regexp: RegExp,
  type: NodeType,
  attrs: (match: RegExpMatchArray) => Attrs | null,
  join: (match: RegExpMatchArray, before: PMNode) => boolean = () => true,
): InputRule {
  return new InputRule(regexp, (state, match, start, end) => {
    if (state.doc.resolve(start).parent.type !== nodes['paragraph']) return null;
    const values = attrs(match);
    const tr = state.tr.delete(start, end);
    const range = tr.doc.resolve(start).blockRange();
    const wrapping = range && findWrapping(range, type, values);
    if (!range || !wrapping) return null;
    tr.wrap(range, wrapping);
    const before = tr.doc.resolve(start - 1).nodeBefore;
    if (before && before.type === type && canJoin(tr.doc, start - 1) && join(match, before)) {
      tr.join(start - 1);
    }
    return tr;
  });
}
