import { Plugin, type Command, type EditorState } from 'prosemirror-state';
import type { EditorView } from 'prosemirror-view';

import { schema } from './schema';
import { backToText } from '@/features/editor/lib/acts-on-text';

/** Where the citation picker opens (client coordinates just below the caret). */
export interface CitationAnchor {
  x: number;
  y: number;
}

/** Asks for a citation marker (`[kb_<source>]`, `[kb_<source>_page_12]`); `null` when cancelled. */
export type RequestCitation = (anchor: CitationAnchor) => Promise<string | null>;

/** What a citation marker cites: the keys inside its brackets, as the parser labels its atom. */
function markerKeys(marker: string): string {
  return marker.replace(/^\[/, '').replace(/\]$/, '');
}

function anchorAt(view: EditorView, pos: number): CitationAnchor {
  try {
    const coords = view.coordsAtPos(pos);
    return { x: coords.left, y: coords.bottom };
  } catch {
    return { x: 80, y: 80 }; // (no layout: the picker opens at a fixed place)
  }
}

/** Code takes no citation, at either end of the selection (the citation goes at its end). */
function canCite(state: EditorState): boolean {
  const { $from, $to, from, to } = state.selection;
  const code = schema.marks['code']!;
  return (
    !$from.parent.type.spec.code &&
    !$to.parent.type.spec.code &&
    !state.doc.rangeHasMark(from, to, code) &&
    !code.isInSet($to.marks())
  );
}

/**
 * Replaces `[from, to)` with a citation atom for `marker`. The engine reads a marker only when it is
 * not glued to the word or citation before it and not followed by `[` or `(` (a link), so a space
 * goes in on the side that needs one.
 */
export function insertCitation(view: EditorView, marker: string, from: number, to: number): void {
  const { state } = view;
  const atom = schema.nodes['atom_inline']!.create({
    source: marker,
    kind: 'citation',
    label: markerKeys(marker),
  });
  const $from = state.doc.resolve(from);
  const $to = state.doc.resolve(to);
  const before = $from.nodeBefore;
  const after = $to.nodeAfter;
  const glued =
    before !== null &&
    (before.type.name === 'atom_inline' ||
      (before.isText && /[\p{L}\p{N}_\]!\\]$/u.test(before.text ?? '')));
  // Whatever follows and is written starting with `[` or `(`: a citation, footnote, link or
  // reference atom, linked text, or literal text.
  const opens =
    after !== null &&
    (after.type.name === 'atom_inline' ||
      after.marks.some((mark) => mark.type.name === 'link') ||
      (after.isText && /^[[(]/.test(after.text ?? '')));
  const tr = state.tr.replaceWith(from, to, atom);
  if (opens) tr.insertText(' ', from + atom.nodeSize);
  if (glued) tr.insertText(' ', from);
  view.dispatch(tr.scrollIntoView());
}

function ask(view: EditorView, request: RequestCitation, from: number, to: number): void {
  const doc = view.state.doc;
  void request(anchorAt(view, to)).then((marker) => {
    if (view.isDestroyed) return;
    if (marker !== null && view.state.doc === doc) insertCitation(view, marker, from, to);
    backToText(() => view.focus());
  });
}

/** The keyboard way to the picker (and the one the editor's menu uses): cite at the selection. */
export function citeCommand(request: () => RequestCitation | undefined): Command {
  return (state, dispatch, view) => {
    const requestCitation = request();
    if (!requestCitation || !canCite(state)) return false;
    // (After a selection, never over it: citing does not delete what is selected.)
    if (dispatch && view) ask(view, requestCitation, state.selection.to, state.selection.to);
    return true;
  };
}

/**
 * Typing `[@` opens the picker; the chosen source replaces the two characters with its marker, and
 * Escape leaves them as typed.
 */
export function citationTrigger(request: () => RequestCitation | undefined): Plugin {
  return new Plugin({
    props: {
      handleTextInput(view, from, to, text) {
        const requestCitation = request();
        if (
          view.composing ||
          text !== '@' ||
          from !== to ||
          !requestCitation ||
          !canCite(view.state)
        )
          return false;
        const $from = view.state.doc.resolve(from);
        if ($from.parentOffset === 0 || view.state.doc.textBetween(from - 1, from) !== '[')
          return false;
        view.dispatch(view.state.tr.insertText('@', from, to));
        ask(view, requestCitation, from - 1, from + 1);
        return true;
      },
    },
  });
}
