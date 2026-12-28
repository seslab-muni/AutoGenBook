import {
  chainCommands,
  createParagraphNear,
  deleteSelection,
  exitCode,
  joinBackward,
  joinForward,
  liftEmptyBlock,
  newlineInCode,
  selectAll,
  selectNodeBackward,
  selectNodeForward,
  splitBlock,
  toggleMark,
} from 'prosemirror-commands';
import { history, redo, undo } from 'prosemirror-history';
import {
  InputRule,
  inputRules,
  textblockTypeInputRule,
  undoInputRule,
} from 'prosemirror-inputrules';
import { keymap } from 'prosemirror-keymap';
import type { MarkType, Node as PMNode } from 'prosemirror-model';
import { liftListItem, sinkListItem, splitListItem } from 'prosemirror-schema-list';
import {
  NodeSelection,
  Plugin,
  PluginKey,
  type Command,
  type EditorState,
  type Transaction,
} from 'prosemirror-state';
import { Decoration, DecorationSet } from 'prosemirror-view';

import {
  headingRule,
  toggleHeading,
  toggleList,
  toggleQuote,
  wrappingRule,
  type FirstHeadingLevel,
} from './formatting';
import { editorKeymap } from '@/features/commands/bindings';
import type { EditorCommandId } from '@/features/commands/keys';
import {
  figrefLabel,
  parseFigrefLabel,
  referenceForm,
  startsSentence,
} from '@/features/editor/lib/figures';

import { isSafeHref } from './safe-href';
import { citationTrigger, citeCommand, type RequestCitation } from './citation-insert';
import { schema } from './schema';

/**
 * Behaviour of the editable Write view: key bindings, Markdown input rules, history and the
 * small plugins that keep the document usable (a place to type after the last block, a Tab that
 * never traps keyboard users, a placeholder). Everything here edits the *editor document*; the
 * source follows through `SourceModel.update`, which is what keeps untouched Markdown intact.
 */

const { nodes, marks } = schema;

export interface EditorCallbacks {
  /** Ctrl/Cmd-S: save now. */
  onFlush: () => void;
  /** Enter on a selected atom: open the Source view on `[from, to)` of the draft (UTF-16 offsets). */
  onEditInSource: (pos: number) => void;
  /** Space on a selected citation: open its passage and check (the keyboard's way to the chip's click). */
  onCitation?: (label: string, pos: number) => void;
  /** Ctrl/Cmd-K: ask for the link target; resolves to `null` when cancelled. */
  requestLink: (current: string | null) => Promise<string | null> | string | null;
  /** `[@` or Ctrl/Cmd-Alt-K: ask for a source to cite (`citation-insert.ts`); absent: no picker. */
  requestCitation?: () => RequestCitation | undefined;
  /** The level of the section's heading 1 in the document (see `formatting.ts`); 1 when absent. */
  firstHeadingLevel?: FirstHeadingLevel;
}

// ---- Tab: indents in lists, and never traps the keyboard ---------------------------------

const tabKey = new PluginKey<{ free: boolean }>('mdTabEscape');

/**
 * `Escape` lets the next `Tab` - only that one - through to the browser (focus moves on) even inside
 * a list, where `Tab` otherwise indents; the Source view has the same escape hatch.
 */
const tabEscape = new Plugin<{ free: boolean }>({
  key: tabKey,
  state: {
    init: () => ({ free: false }),
    apply: (tr, value) => {
      const meta = tr.getMeta(tabKey) as boolean | undefined;
      return meta === undefined ? value : { free: meta };
    },
  },
  props: {
    handleKeyDown(view, event) {
      const free = tabKey.getState(view.state)?.free ?? false;
      if (event.key === 'Escape') {
        view.dispatch(view.state.tr.setMeta(tabKey, true));
        return false;
      }
      if (['Shift', 'Control', 'Alt', 'Meta'].includes(event.key)) return false;
      // The next Tab is the browser's (focus moves on); any other key, and the Tab after it, are not.
      if (free) view.dispatch(view.state.tr.setMeta(tabKey, false));
      return false;
    },
  },
});

const inList = (state: EditorState) => {
  const { $from } = state.selection;
  for (let depth = $from.depth; depth > 0; depth -= 1) {
    if ($from.node(depth).type === nodes['list_item']) return true;
  }
  return false;
};

const tabCommand =
  (inner: Command): Command =>
  (state, dispatch, view) => {
    if (tabKey.getState(state)?.free) return false;
    if (!inList(state)) return false;
    // In a list the key always belongs to the editor (a no-op at the first item, rather than a jump).
    inner(state, dispatch, view);
    return true;
  };

// ---- marks and links ----------------------------------------------------------------------

/** The range of the link mark around `pos`, or null. */
function linkRangeAt(doc: PMNode, pos: number): { from: number; to: number; href: string } | null {
  const link = marks['link']!;
  const $pos = doc.resolve(pos);
  const parent = $pos.parent;
  const start = $pos.start();
  let found: { from: number; to: number; href: string } | null = null;
  parent.forEach((child, offset) => {
    const mark = child.marks.find((m) => m.type === link);
    const from = start + offset;
    const to = from + child.nodeSize;
    if (mark && pos >= from && pos <= to) {
      const joined = found && found.to === from && found.href === mark.attrs['href'];
      found = joined
        ? { from: found!.from, to, href: found!.href }
        : { from, to, href: mark.attrs['href'] as string };
    }
  });
  return found;
}

/**
 * Ctrl/Cmd-K: set, change or remove (empty target) the link on the selection or on the link around
 * the caret; with nothing selected outside a link, the address goes in as linked text.
 */
function linkCommand(callbacks: EditorCallbacks): Command {
  return (state, dispatch, view) => {
    const link = marks['link']!;
    // In code there is no link: the key does nothing there (and stays the editor's, not the
    // browser's search bar), while the toolbar shows it disabled (a dry run says no).
    if (state.selection.$from.parent.type.spec.code) return dispatch !== undefined;
    let { from, to } = state.selection;
    const around = linkRangeAt(state.doc, from);
    const insert = state.selection.empty && !around;
    if (state.selection.empty && around) ({ from, to } = around);
    if (!dispatch || !view) return true;
    const doc = state.doc;
    const current = around?.href ?? null;
    void Promise.resolve(callbacks.requestLink(current)).then((href) => {
      if (href === null || view.isDestroyed || view.state.doc !== doc) return;
      const target = href.trim();
      // (Only addresses the view will keep as links, whatever the prompt let through.)
      if (target !== '' && !isSafeHref(target)) return;
      const tr = view.state.tr;
      if (insert) {
        if (target === '') return;
        tr.insert(from, schema.text(target, [link.create({ href: target, title: '' })]));
      } else {
        tr.removeMark(from, to, link);
        if (target !== '') tr.addMark(from, to, link.create({ href: target, title: '' }));
      }
      view.dispatch(tr);
      view.focus();
    });
    return true;
  };
}

/**
 * `**bold**`, `__bold__`, `*em*`, `_em_`, `~~strike~~` and `` `code` `` typed out become marks. The regexp's
 * first group is the character before the opening delimiter (kept), the second the text.
 */
function markRule(regexp: RegExp, type: MarkType): InputRule {
  return new InputRule(
    regexp,
    (state, match, start, end) => {
      const lead = match[1] ?? '';
      const inner = match[2];
      if (!inner || /^\s|\s$/.test(inner)) return null;
      // `start..end` is what is in the document of the match (the closing delimiter's last
      // character is still being typed); all of it but the text itself goes.
      const tr = state.tr.replaceWith(
        start + lead.length,
        end,
        schema.text(inner, [type.create()]),
      );
      return tr.removeStoredMark(type);
    },
    { inCodeMark: false },
  );
}

const NOT_ATOM = '\\ufffc';

function inputRulesPlugin(firstHeadingLevel: FirstHeadingLevel): Plugin {
  const heading = headingRule(firstHeadingLevel);
  const bullet = wrappingRule(/^\s*([-+*])\s$/, nodes['bullet_list']!, (match) => ({
    marker: match[1]!,
    tight: true,
  }));
  const ordered = wrappingRule(
    /^(\d{1,9})([.)])\s$/,
    nodes['ordered_list']!,
    (match) => ({ start: Number(match[1]), delim: match[2]!, step: 1, tight: true }),
    (match, node) => node.childCount + (node.attrs['start'] as number) === Number(match[1]),
  );
  const quote = wrappingRule(/^\s*>\s$/, nodes['blockquote']!, () => null);
  const code = textblockTypeInputRule(/^```([\w-]*)\s$/, nodes['code_block']!, (match) => ({
    info: match[1] ?? '',
    fence: '`',
  }));
  return inputRules({
    rules: [
      heading,
      bullet,
      ordered,
      quote,
      code,
      // **bold**, __bold__, ~~strike~~, `code`, *em*, _em_ - the closing delimiter completes the
      // rule. (`_` never inside a word, in any script: `snake_case` is text, as in Markdown.)
      markRule(new RegExp(`(^|[^*])\\*\\*([^*${NOT_ATOM}]+)\\*\\*$`), marks['strong']!),
      markRule(new RegExp(`(^|[^_\\p{L}\\p{N}])__([^_${NOT_ATOM}]+)__$`, 'u'), marks['strong']!),
      markRule(new RegExp(`(^|[^~])~~([^~${NOT_ATOM}]+)~~$`), marks['strike']!),
      markRule(new RegExp(`(^|[^\`])\`([^\`${NOT_ATOM}]+)\`$`), marks['code']!),
      markRule(new RegExp(`(^|[^*])\\*([^*${NOT_ATOM}]+)\\*$`), marks['em']!),
      markRule(new RegExp(`(^|[^_\\p{L}\\p{N}])_([^_${NOT_ATOM}]+)_$`, 'u'), marks['em']!),
    ],
  });
}

/**
 * Gives back the characters a Markdown conversion that has just happened took (Backspace or undo
 * right after it). The change joins the conversion's undo step, so the next undo goes on to what was
 * before it and never brings the conversion back; redo restores the typed characters.
 */
const revertInputRule: Command = (state, dispatch) =>
  undoInputRule(state, dispatch && ((tr) => dispatch(tr.setMeta('appendedTransaction', tr))));

// ---- a place to type after the last block ---------------------------------------------------

const trailingParagraph = new Plugin({
  appendTransaction(trs, _old, state) {
    const last = state.doc.lastChild;
    const first = state.doc.firstChild;
    const needEnd = !last || last.type !== nodes['paragraph'];
    const needStart = first?.type === nodes['atom_block'];
    if (!needEnd && !needStart) return null;
    // Not part of the draft (an empty paragraph has no source) and not worth an undo step.
    const tr = state.tr;
    if (needEnd) tr.insert(tr.doc.content.size, nodes['paragraph']!.create());
    if (needStart) tr.insert(0, nodes['paragraph']!.create());
    // An input rule that has just fired (a heading typed as `## `) can still be undone with
    // Backspace; this extra transaction must not make the rule's plugin forget it. Positions
    // before the document's end do not move.
    const rules = state.plugins.find((plugin) => plugin.spec['isInputRules']);
    const fired = rules ? trs.map((t) => t.getMeta(rules) as unknown).find(Boolean) : null;
    if (rules && fired && !needStart) tr.setMeta(rules, fired);
    return tr.setMeta('addToHistory', false);
  },
});

const placeholderKey = new PluginKey('mdPlaceholder');

function placeholderPlugin(text: string): Plugin {
  return new Plugin({
    key: placeholderKey,
    props: {
      decorations(state) {
        const { doc } = state;
        if (
          doc.childCount !== 1 ||
          doc.firstChild!.type !== nodes['paragraph'] ||
          doc.firstChild!.content.size > 0
        ) {
          return null;
        }
        return DecorationSet.create(doc, [
          Decoration.node(0, doc.firstChild!.nodeSize, {
            class: 'md-placeholder',
            'data-placeholder': text,
          }),
        ]);
      },
    },
  });
}

// ---- commands -------------------------------------------------------------------------------

/** Enter on a selected atom opens Source on it. */
function editAtomCommand(callbacks: EditorCallbacks): Command {
  return (state) => {
    const { selection } = state;
    if (!(selection instanceof NodeSelection)) return false;
    const type = selection.node.type.name;
    if (type !== 'atom_block' && type !== 'atom_inline') return false;
    callbacks.onEditInSource(selection.from);
    return true;
  };
}

/** Space on a selected citation opens its passage and check, as clicking the chip does. */
function openCitationCommand(callbacks: EditorCallbacks): Command {
  return (state) => {
    const { selection } = state;
    if (!(selection instanceof NodeSelection)) return false;
    const node = selection.node;
    if (node.type.name !== 'atom_inline' || node.attrs['kind'] !== 'citation') return false;
    callbacks.onCitation?.(node.attrs['label'] as string, selection.from);
    return true;
  };
}

const hardBreak: Command = (state, dispatch) => {
  const type = nodes['hard_break']!;
  if (state.selection.$from.parent.type.spec.code) return false;
  // A heading is one line: Shift+Enter there does nothing (it is not an error).
  if (state.selection.$from.parent.type === nodes['heading']) return true;
  if (dispatch) dispatch(state.tr.replaceSelectionWith(type.create()).scrollIntoView());
  return true;
};

const wrapMarks = (type: MarkType): Command => toggleMark(type);

/** Code on a selection: the text in it. An atom is source that is read, not text to put in a code span. */
const toggleCode: Command = (state, dispatch) => {
  const code = marks['code']!;
  const { from, to, empty } = state.selection;
  if (empty) return toggleMark(code)(state, dispatch);
  if (dispatch) {
    const tr = state.tr;
    if (state.doc.rangeHasMark(from, to, code)) tr.removeMark(from, to, code);
    else {
      state.doc.nodesBetween(from, to, (node, pos) => {
        if (node.isText) {
          tr.addMark(Math.max(from, pos), Math.min(to, pos + node.nodeSize), code.create());
        }
      });
    }
    dispatch(tr.scrollIntoView());
  }
  return true;
};

/**
 * Keeps each figure reference's sentence-start flag ("Obr. 3.2" vs "obr. 3.2") in step with the
 * text before it as the user types: the flag is display only (the atom's source is unchanged), so
 * the Markdown and the undo history are untouched.
 */
function figureReferenceCase(): Plugin {
  return new Plugin({
    appendTransaction(transactions, _old, state) {
      if (!transactions.some((tr) => tr.docChanged)) return null;
      let tr: Transaction | null = null;
      state.doc.descendants((node, pos) => {
        if (node.type.name !== 'atom_inline' || node.attrs['kind'] !== 'figref') return;
        const $pos = state.doc.resolve(pos);
        // Only a top-level paragraph's text is the source's own text from its start; in a list
        // item, a quote or a heading the source has markup around it, so the parsed label stands
        // (the source it was parsed from, as the engine reads it).
        if ($pos.depth !== 1 || $pos.parent.type.name !== 'paragraph') return;
        const sourceOf = (leaf: { type: { name: string }; attrs: Record<string, unknown> }) =>
          leaf.type.name === 'hard_break' || leaf.type.name === 'soft_break'
            ? '\n'
            : String(leaf.attrs['source'] ?? '');
        const before = $pos.parent.textBetween(0, $pos.parentOffset, '\n', sourceOf);
        const after = $pos.parent.textBetween(
          $pos.parentOffset + node.nodeSize,
          $pos.parent.content.size,
          '\n',
          sourceOf,
        );
        const { key } = parseFigrefLabel(node.attrs['label'] as string);
        const label = figrefLabel(key, startsSentence(before), referenceForm(before, after, key));
        if (label === node.attrs['label']) return;
        tr ??= state.tr.setMeta('addToHistory', false);
        tr.setNodeMarkup(pos, undefined, { ...node.attrs, label });
      });
      return tr;
    },
  });
}

/**
 * The Write view's commands by id: its keymap binds each to the keys of the same id, and the editor
 * handle runs them by id (the command palette).
 */
export type { EditorCommandId };

export function editorCommands(callbacks: EditorCallbacks): Record<EditorCommandId, Command> {
  const firstHeadingLevel = () => callbacks.firstHeadingLevel?.() ?? 1;
  const heading = (level: number) => toggleHeading(level, firstHeadingLevel);
  return {
    // Right after a Markdown conversion, undo gives the typed characters back (as Backspace).
    'editor.undo': chainCommands(revertInputRule, undo),
    'editor.redo': redo,
    'editor.bold': wrapMarks(marks['strong']!),
    'editor.italic': wrapMarks(marks['em']!),
    'editor.code': toggleCode,
    'editor.link': linkCommand(callbacks),
    'editor.cite': citeCommand(() => callbacks.requestCitation?.()),
    'editor.paragraph': heading(0),
    'editor.heading1': heading(1),
    'editor.heading2': heading(2),
    'editor.heading3': heading(3),
    'editor.heading4': heading(4),
    'editor.heading5': heading(5),
    'editor.heading6': heading(6),
    'editor.orderedList': toggleList(nodes['ordered_list']!, {
      start: 1,
      delim: '.',
      step: 1,
      tight: true,
    }),
    'editor.bulletList': toggleList(nodes['bullet_list']!, { marker: '-', tight: true }),
    'editor.quote': toggleQuote,
    'editor.save': () => {
      callbacks.onFlush();
      return true;
    },
  };
}

export function buildPlugins(callbacks: EditorCallbacks, placeholder: string): Plugin[] {
  const listItem = nodes['list_item']!;
  // (A selection between top-level blocks, which ProseMirror's own commands do not expect, does nothing.)
  const betweenBlocks: Command = (state) => state.selection.$from.depth === 0;
  const enter = chainCommands(
    editAtomCommand(callbacks),
    betweenBlocks,
    newlineInCode,
    splitListItem(listItem),
    createParagraphNear,
    liftEmptyBlock,
    splitBlock,
  );
  const backspace = chainCommands(
    revertInputRule,
    deleteSelection,
    joinBackward,
    selectNodeBackward,
  );
  const del = chainCommands(deleteSelection, joinForward, selectNodeForward);
  const firstHeadingLevel = () => callbacks.firstHeadingLevel?.() ?? 1;
  const shortcuts = Object.entries(editorCommands(callbacks)).flatMap(([id, command]) =>
    Object.entries(editorKeymap(id as EditorCommandId, command)),
  );
  return [
    inputRulesPlugin(firstHeadingLevel),
    history(),
    keymap({
      // The shortcuts, from the app's one table of keys (`features/commands/keys.ts`).
      ...Object.fromEntries(shortcuts),
      // Keys that type or move the caret, not shortcuts.
      Tab: tabCommand(sinkListItem(listItem)),
      'Shift-Tab': tabCommand(liftListItem(listItem)),
      'Shift-Enter': hardBreak,
      Enter: enter,
      'Mod-Enter': exitCode,
      ' ': openCitationCommand(callbacks),
      Backspace: backspace,
      'Mod-Backspace': backspace,
      Delete: del,
      'Mod-Delete': del,
      'Mod-a': selectAll,
    }),
    tabEscape,
    citationTrigger(() => callbacks.requestCitation?.()),
    trailingParagraph,
    placeholderPlugin(placeholder),
    figureReferenceCase(),
  ];
}
