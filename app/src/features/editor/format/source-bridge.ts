import { Prec, type Extension } from '@codemirror/state';
import { EditorView, keymap } from '@codemirror/view';

import { editorKeys } from '@/features/commands/bindings';
import { isShortcutId } from '@/features/commands/keys';
import { isSafeHref } from '@/features/editor/wysiwyg/safe-href';

import { FORMAT_IDS, NO_FORMAT_STATE, type FormatId, type FormatTarget } from './format-ids';
import {
  FORMAT_EVENT,
  canInsertInline,
  citeAt,
  linkAt,
  linkTo,
  relink,
  runSourceFormat,
  sourceFormatState,
  type SourceFormatContext,
} from './source-format';
import { backToText } from '@/features/editor/lib/acts-on-text';

/** Where a prompt opens (client coordinates just below the selection). */
export interface AskAnchor {
  x: number;
  y: number;
}

/** What the Source view asks the person before it formats: a link's address, a source to cite. */
export interface SourceAsker {
  link: (current: string | null, anchor: AskAnchor) => Promise<string | null>;
  cite: (anchor: AskAnchor) => Promise<string | null>;
}

/**
 * The Source view's side of the formatting toolbar (issue #487): the CodeMirror extension that binds
 * the formatting keys to the same commands as the toolbar and tells the toolbar of every change, and
 * the `FormatTarget` the toolbar and the palette run. One per open section; the view is attached
 * when CodeMirror creates it. A LaTeX section is never formatted: the bridge is off there and its
 * keys fall through to CodeMirror's own.
 */
export class SourceFormatBridge {
  private view: EditorView | null = null;
  private readonly listeners = new Set<() => void>();
  /** The section's heading levels. */
  private ctx: SourceFormatContext = { firstHeadingLevel: 1 };
  /** The prompts' host (`SourceAsks`), while it is mounted. */
  private asker: SourceAsker | null = null;
  /** Whether citing is possible (the section has sources). */
  private canCite = false;
  /** Whether the section is Markdown (formatting applies at all). */
  private enabled = true;

  readonly extension: Extension = [
    EditorView.updateListener.of((update) => {
      if (update.docChanged || update.selectionSet || update.focusChanged) this.notify();
    }),
    // Above CodeMirror's own keys (Ctrl+I selects the parent syntax node there).
    Prec.high(
      keymap.of(
        FORMAT_IDS.flatMap((id) =>
          !isShortcutId(id) || id === 'editor.undo' || id === 'editor.redo'
            ? []
            : editorKeys(id).map((key) => ({
                key,
                run: (view: EditorView) => {
                  if (view.state.readOnly || !this.enabled) return false;
                  this.run(id);
                  // (Handled even where it does nothing: Ctrl+B is no bookmark inside the editor.)
                  return true;
                },
              })),
        ),
      ),
    ),
  ];

  readonly target: FormatTarget = {
    view: 'source',
    state: () => {
      const { view } = this;
      if (!view || view.state.readOnly || !this.enabled) return NO_FORMAT_STATE;
      const state = sourceFormatState(view.state, this.ctx);
      if (!this.canCite || !this.asker) {
        const can = new Set(state.can);
        can.delete('editor.cite');
        if (!this.asker) can.delete('editor.link');
        return { ...state, can };
      }
      return state;
    },
    run: (id) => this.run(id),
    subscribe: (listener) => {
      this.listeners.add(listener);
      return () => this.listeners.delete(listener);
    },
  };

  /**
   * The section's heading levels, whether it has sources to cite and whether it is Markdown at all
   * (the sheet, on every change).
   */
  configure(ctx: SourceFormatContext, canCite: boolean, enabled = true) {
    this.ctx = ctx;
    this.canCite = canCite;
    this.enabled = enabled;
    this.notify();
  }

  /** The host of the prompts, while it is mounted (`SourceAsks`). */
  setAsker(asker: SourceAsker | null) {
    this.asker = asker;
    this.notify();
  }

  attach(view: EditorView | null) {
    this.view = view;
    this.notify();
  }

  notify() {
    for (const listener of this.listeners) listener();
  }

  private anchor(view: EditorView, pos: number): AskAnchor {
    const coords = view.coordsAtPos(pos);
    return coords ? { x: coords.left, y: coords.bottom } : { x: 80, y: 80 };
  }

  run(id: FormatId): boolean {
    const { view } = this;
    if (!view || view.state.readOnly || !this.enabled) return false;
    view.focus();
    if (id === 'editor.link') return this.link(view);
    if (id === 'editor.cite') return this.cite(view);
    return runSourceFormat(view, id, this.ctx);
  }

  /**
   * As in the Write view: the form opens on the link around the caret (to change its address, or
   * remove it with an empty one), or links the selection (with nothing selected the address goes
   * in as the link's text). The range is the one asked about; nothing happens if the text changed
   * meanwhile.
   */
  private link(view: EditorView): boolean {
    const asker = this.asker;
    if (!asker) return false;
    const { from, to } = view.state.selection.main;
    const around = linkAt(view.state, from, from);
    if (!around && !canInsertInline(view.state)) return false;
    const doc = view.state.doc;
    void asker.link(around?.href ?? null, this.anchor(view, from)).then((href) => {
      if (this.view !== view) return;
      const target = href?.trim() ?? null;
      // (Only addresses the view keeps as links, whatever the form let through.)
      const usable = target !== null && (target === '' || isSafeHref(target));
      if (usable && view.state.doc === doc) {
        const spec = around
          ? relink(view.state, from, target)
          : target
            ? linkTo(view.state, from, to, target)
            : null;
        if (spec) view.dispatch({ ...spec, ...FORMAT_EVENT });
      }
      backToText(() => view.focus());
    });
    return true;
  }

  private cite(view: EditorView): boolean {
    const asker = this.asker;
    if (!asker || !this.canCite || !canInsertInline(view.state)) return false;
    const doc = view.state.doc;
    const at = view.state.selection.main.to;
    void asker.cite(this.anchor(view, at)).then((marker) => {
      if (this.view !== view) return;
      if (marker && view.state.doc === doc) {
        view.dispatch({ ...citeAt(view.state, at, marker), ...FORMAT_EVENT });
      }
      backToText(() => view.focus());
    });
    return true;
  }
}
