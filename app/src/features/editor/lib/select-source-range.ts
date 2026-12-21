import { EditorView } from '@codemirror/view';

/** Selects `[from, to)` and scrolls it to the middle of the view (the book search's hit). */
export function selectSourceRange(view: EditorView, from: number, to: number) {
  const length = view.state.doc.length;
  const anchor = Math.min(from, length);
  const head = Math.min(to, length);
  view.dispatch({
    selection: { anchor, head },
    effects: EditorView.scrollIntoView(anchor, { y: 'center' }),
  });
}
