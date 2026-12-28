import type { MarkType, Node as PMNode } from 'prosemirror-model';
import {
  NodeSelection,
  TextSelection,
  type Command,
  type EditorState,
  type Transaction,
} from 'prosemirror-state';

import {
  FORMAT_IDS,
  HEADING_IDS,
  TABLE_FIRST_CELL,
  TABLE_SKELETON,
  type FormatId,
  type FormatState,
} from '@/features/editor/format/format-ids';
import type { EditorCommandId } from '@/features/commands/keys';

import { schema } from './schema';

/**
 * The Write view's part of the formatting toolbar (issue #487): what the selection is in (pressed
 * buttons), which commands would do something there, and the commands that have no key - formulas
 * and tables. Those are atoms here (their source is edited in the Source view): the selected text
 * becomes the formula, and an insert with nothing to take opens the Source view on the new atom's
 * placeholder, ready to type over.
 */

const { nodes, marks } = schema;

/** Opens the Source view on `[from, to)` of the source of the atom at editor position `pos`. */
export type RevealInSource = (pos: number, from: number, to: number) => void;

/** The formatting commands with no key of their own. */
export type WriteInsertId = 'editor.math' | 'editor.displayMath' | 'editor.table';

const isAtom = (
  node: PMNode | null | undefined,
  type: 'atom_inline' | 'atom_block',
  kind: string,
) => !!node && node.type === nodes[type] && node.attrs['kind'] === kind;

function selectedAtom(state: EditorState, type: 'atom_inline' | 'atom_block', kind: string) {
  const { selection } = state;
  return selection instanceof NodeSelection && isAtom(selection.node, type, kind)
    ? selection.node
    : null;
}

/**
 * The selected text when it is plain text in one textblock (no atom, no code, no `$`, which would
 * end a formula), without the spaces at its ends, and its range without them; '' when empty.
 */
function plainSelection(state: EditorState): { text: string; from: number; to: number } | null {
  const { $from, $to, from, to, empty } = state.selection;
  if (!$from.parent.isTextblock || $from.parent.type.spec.code || !$from.sameParent($to)) {
    return null;
  }
  if (empty) return { text: '', from, to };
  let plain = true;
  state.doc.nodesBetween(from, to, (node) => {
    if (node.isInline && !node.isText) plain = false;
    if (node.isText && marks['code']!.isInSet(node.marks)) plain = false;
  });
  const raw = state.doc.textBetween(from, to);
  const text = raw.trim();
  if (!plain || text === '' || text.includes('$')) return null;
  const lead = raw.length - raw.trimStart().length;
  const trail = raw.length - raw.trimEnd().length;
  // (Plain text: one position per character.)
  return { text, from: from + lead, to: to - trail };
}

/** Where a new block goes: after the top-level block with the selection, or in place of an empty paragraph. */
function placeBlock(tr: Transaction, state: EditorState, block: PMNode): number {
  const { $from } = state.selection;
  const top = $from.depth > 0 ? $from.node(1) : null;
  if (state.selection instanceof NodeSelection && $from.depth === 0) {
    const at = state.selection.to;
    tr.insert(at, block);
    return at;
  }
  if (top && top.type === nodes['paragraph'] && top.content.size === 0) {
    const at = $from.before(1);
    tr.replaceWith(at, at + top.nodeSize, block);
    return at;
  }
  const at = $from.depth > 0 ? $from.after(1) : state.selection.from;
  tr.insert(at, block);
  return at;
}

/** The top-level position of `block` in `doc` (after an insert that may have split a paragraph). */
function findTop(doc: PMNode, block: PMNode, near: number): number | null {
  let found: number | null = null;
  doc.forEach((node, offset) => {
    if (found === null && node === block && offset >= near - 2) found = offset;
  });
  return found;
}

/**
 * An inline formula: the selected text becomes one, a selected formula becomes its text again, and
 * with nothing selected a placeholder formula goes in and the Source view opens on it.
 */
export function toggleInlineMath(reveal: RevealInSource): Command {
  return (state, dispatch) => {
    const atom = selectedAtom(state, 'atom_inline', 'math');
    if (atom) {
      const { from, to } = state.selection;
      if (dispatch) {
        const tex = String(atom.attrs['label'] ?? '');
        const tr = state.tr.replaceWith(from, to, tex ? schema.text(tex) : []);
        tr.setSelection(TextSelection.create(tr.doc, from, from + tex.length));
        dispatch(tr.scrollIntoView());
      }
      return true;
    }
    const selected = plainSelection(state);
    if (selected === null) return false;
    const { text: tex, from, to } = selected;
    if (dispatch) {
      const body = tex || 'x';
      const node = nodes['atom_inline']!.create({ source: `$${body}$`, kind: 'math', label: body });
      const tr = state.tr.replaceWith(from, to, node);
      tr.setSelection(NodeSelection.create(tr.doc, from));
      dispatch(tr.scrollIntoView());
      if (!tex) reveal(from, 1, 2);
    }
    return true;
  };
}

/**
 * A display formula: a selection in a paragraph becomes one in its own block (the paragraph splits
 * around it), a selected one becomes a paragraph of its text again, and with nothing selected a
 * placeholder goes in after the block and the Source view opens on it.
 */
export function toggleDisplayMath(reveal: RevealInSource): Command {
  return (state, dispatch) => {
    const atom = selectedAtom(state, 'atom_block', 'math');
    if (atom) {
      if (dispatch) {
        const { from, to } = state.selection;
        const tex = String(atom.attrs['label'] ?? '');
        const paragraph = nodes['paragraph']!.create(null, tex ? schema.text(tex) : null);
        const tr = state.tr.replaceWith(from, to, paragraph);
        tr.setSelection(TextSelection.create(tr.doc, from + 1, from + 1 + tex.length));
        dispatch(tr.scrollIntoView());
      }
      return true;
    }
    const { $from, empty } = state.selection;
    let tex = '';
    if (!empty) {
      // (A formula block is top-level: a selection in a list, a quote or a heading cannot split out.)
      const selected = plainSelection(state);
      if (selected === null || $from.depth !== 1 || $from.parent.type !== nodes['paragraph']) {
        return false;
      }
      tex = selected.text;
    } else if ($from.parent.type.spec.code) {
      return false;
    }
    if (dispatch) {
      const body = tex || 'x';
      const block = nodes['atom_block']!.create({
        source: `$$\n${body}\n$$`,
        kind: 'math',
        label: body,
      });
      const tr = state.tr;
      let at: number | null;
      if (tex) {
        const near = state.selection.from;
        tr.replaceSelectionWith(block, false);
        at = findTop(tr.doc, block, tr.mapping.map(near, -1) - 1);
      } else {
        at = placeBlock(tr, state, block);
      }
      if (at === null) return false;
      tr.setSelection(NodeSelection.create(tr.doc, at));
      dispatch(tr.scrollIntoView());
      if (!tex) reveal(at, 3, 4);
    }
    return true;
  };
}

/** A table after the block with the selection; the Source view opens on its first cell. */
export function insertTable(reveal: RevealInSource): Command {
  return (state, dispatch) => {
    if (state.selection.$from.parent.type.spec.code) return false;
    if (dispatch) {
      const block = nodes['atom_block']!.create({
        source: TABLE_SKELETON,
        kind: 'table',
        label: 'Table',
      });
      const tr = state.tr;
      const at = placeBlock(tr, state, block);
      tr.setSelection(NodeSelection.create(tr.doc, at));
      dispatch(tr.scrollIntoView());
      reveal(at, TABLE_FIRST_CELL.from, TABLE_FIRST_CELL.to);
    }
    return true;
  };
}

export function writeInsertCommands(reveal: RevealInSource): Record<WriteInsertId, Command> {
  return {
    'editor.math': toggleInlineMath(reveal),
    'editor.displayMath': toggleDisplayMath(reveal),
    'editor.table': insertTable(reveal),
  };
}

// ---- what the toolbar shows -------------------------------------------------------------------

function markActive(state: EditorState, type: MarkType): boolean {
  const { from, to, empty, $from } = state.selection;
  if (empty) return !!type.isInSet(state.storedMarks ?? $from.marks());
  return state.doc.rangeHasMark(from, to, type);
}

/**
 * The toolbar's view of the Write view's selection: `commands` are the view's commands by id (the
 * keyed ones and `writeInsertCommands`), tried without being run.
 */
export function writeFormatState(
  state: EditorState,
  commands: Record<EditorCommandId | WriteInsertId, Command>,
  firstHeadingLevel: number,
  readOnly: boolean,
): FormatState {
  const can = new Set<FormatId>();
  if (!readOnly) {
    for (const id of FORMAT_IDS) {
      const command = commands[id];
      if (command && command(state)) can.add(id);
    }
  }
  const active = new Set<FormatId>();
  if (markActive(state, marks['strong']!)) active.add('editor.bold');
  if (markActive(state, marks['em']!)) active.add('editor.italic');
  if (markActive(state, marks['code']!)) active.add('editor.code');
  const { $from } = state.selection;
  if (marks['link']!.isInSet($from.marks()) || markActive(state, marks['link']!)) {
    active.add('editor.link');
  }
  if (selectedAtom(state, 'atom_inline', 'math')) active.add('editor.math');
  if (selectedAtom(state, 'atom_block', 'math')) active.add('editor.displayMath');
  let inList = false;
  for (let depth = $from.depth; depth > 0; depth -= 1) {
    const type = $from.node(depth).type;
    if (type === nodes['blockquote']) active.add('editor.quote');
    if (!inList && (type === nodes['bullet_list'] || type === nodes['ordered_list'])) {
      inList = true;
      active.add(type === nodes['bullet_list'] ? 'editor.bulletList' : 'editor.orderedList');
    }
  }
  let heading: number | null = null;
  if ($from.depth === 1 && $from.parent.isTextblock && !$from.parent.type.spec.code) {
    if ($from.parent.type === nodes['heading']) {
      const first = Math.max(1, Math.floor(firstHeadingLevel));
      const level = $from.parent.attrs['level'] as number;
      // (Above the section's levels: none of its headings; as in the Source view.)
      heading = level < first ? 0 : level - first + 1;
      if (heading > 0) active.add(HEADING_IDS[Math.min(6, heading) - 1]!);
    } else if ($from.parent.type === nodes['paragraph']) {
      heading = 0;
    }
  }
  return { can, active, heading };
}
