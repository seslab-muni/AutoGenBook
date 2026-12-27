import {
  NodeSelection,
  Selection,
  TextSelection,
  type Command,
  type Plugin,
  type Transaction,
} from 'prosemirror-state';
import { EditorView } from 'prosemirror-view';

import type { TextRange } from '@/features/editor/lib/anchors';
import {
  cleanCaption,
  figrefLabel,
  lonePlacement,
  placementSource,
  referenceSource,
  startsSentence,
} from '@/features/editor/lib/figures';
import { selectionInfo } from '@/features/editor/lib/selection-info';
import { clusterSignature, type SourceNames } from '@/features/editor/lib/citation-keys';
import type { CitationStatuses } from '@/features/editor/lib/citation-evidence';
import type { RagCitation } from '@/features/editor/lib/rag-citation';
import type { CitationRendering } from '@/features/editor/lib/citation-rendering';
import {
  highlightIdsAtPoint,
  paintHighlights,
  supportsCustomHighlights,
} from '@/features/editor/lib/write-highlights';
import type { EditorSelection } from '@/stores/editor-selection-store';

import {
  cleanPastedHtml,
  containerSafe,
  markdownSlice,
  parseClipboardText,
  pasteBlocks,
  sliceToMarkdown,
} from './clipboard';
import { EditorCore } from './core';
import {
  anchorIdsAt,
  highlightDecorations,
  locateHighlights,
  mapTracked,
  trackedFrom,
  trackedMatches,
  trackedPositions,
  type HighlightInput,
  type TrackedHighlight,
} from './editor-highlights';
import { AtomHost, nodeViews } from './node-views';
import { pastedHeadings } from './formatting';
import { citeCommand, type RequestCitation } from './citation-insert';
import {
  buildPlugins,
  editorCommands,
  type EditorCallbacks,
  type EditorCommandId,
} from './plugins';
import { schema } from './schema';
import { writeFormatState, writeInsertCommands, type WriteInsertId } from './write-format';
import type { FormatId, FormatState } from '@/features/editor/format/format-ids';

export interface ControllerProps {
  /** The draft (LF text). The editor adopts it when it differs from what the editor itself last produced. */
  value: string;
  onChange: (value: string) => void;
  onFlush: () => void;
  readOnly: boolean;
  citations: readonly RagCitation[];
  sourceNames: SourceNames;
  /** The project's citations in its style (`CitationRenderingContext`). */
  rendering: CitationRendering;
  onCitationClick?: ((signature: string, offset: number | null) => void) | undefined;
  /** The section's citation statuses by marker offset (issue #367); null: none shown. */
  statuses?: CitationStatuses | null | undefined;
  /** Located anchors (UTF-16 offsets over the draft). */
  highlights: readonly HighlightInput[];
  focusedId: string | null;
  onHighlightClick: (ids: string[]) => void;
  /** After every edit: where the tracked ranges went (`null`: swallowed by the edit). */
  onHighlightsMapped: (ranges: Map<string, TextRange | null>) => void;
  onSelectionChange: (selection: EditorSelection | null) => void;
  /** Open the Source view on this range of the draft (an atom's source). */
  onEditInSource: (range: { from: number; to: number }) => void;
  /** An edit was refused because it cannot be written as Markdown that reads back as itself. */
  onRefused: () => void;
  requestLink: (current: string | null) => Promise<string | null> | string | null;
  /** Ask for a source to cite (`[@`, Ctrl/Cmd-Alt-K); absent when there is nothing to cite. */
  requestCitation?: RequestCitation | undefined;
  /** The document level of the section's heading 1 (`formatting.ts`). */
  firstHeadingLevel: number;
  placeholder: string;
  ariaLabel: string;
  /** Keys typed into the read-only first paint before the editor was there, in order: replayed once. */
  initialInput?: readonly string[] | undefined;
  /** Where the selection starts out (UTF-16 offsets over the draft), e.g. carried over from the Source view. Asked once. */
  initialSelection?:
    (() => { from: number; to: number; focus?: boolean; reveal?: boolean } | null) | undefined;
}

/**
 * The editable Write view without React: a ProseMirror view over an `EditorCore` (the editor
 * document plus the source model), the anchors tracked through its edits, and the painting of
 * highlights. The React component only creates it, forwards props and renders atoms.
 *
 * Contract with the owner of the draft: `onChange` is called with the new source after every edit
 * that changed it; a `value` that is not one the editor produced (or is producing) replaces the
 * whole content without entering the undo history.
 */
/**
 * React saves the focused element's selection before every commit, and for an element whose
 * `contentEditable` reads `"true"` it does so by walking the element's whole DOM tree (it counts
 * text offsets). The editor's DOM is the whole section - tens of thousands of nodes with KaTeX - and
 * the sheet commits on every keystroke, so that walk cost several milliseconds per key. ProseMirror
 * owns this element and its selection, so React's save/restore is of no use here: the element
 * answers `"inherit"` (the real attribute stays `"true"`, nothing else reads the property), which is
 * not one of the values React's check looks for.
 */
export function keepReactOutOfTheEditor(dom: HTMLElement): boolean {
  const install = (el: HTMLElement) =>
    Object.defineProperty(el, 'contentEditable', {
      configurable: true,
      get(this: HTMLElement) {
        const attr = this.getAttribute('contenteditable');
        return attr === 'true' ? 'inherit' : (attr ?? 'inherit');
      },
      set(this: HTMLElement, value: string) {
        this.setAttribute('contenteditable', value);
      },
    });
  // The workaround rests on the property being something a script can shadow on one element. Check
  // that on a probe first; where it does not hold the editor simply goes without the workaround
  // (React walks the tree on commit: slower on a long section, nothing else).
  try {
    const probe = dom.ownerDocument.createElement('div');
    probe.setAttribute('contenteditable', 'true');
    install(probe);
    if (probe.contentEditable === 'true' || probe.getAttribute('contenteditable') !== 'true') {
      return false;
    }
    install(dom);
    return true;
  } catch {
    return false;
  }
}

const DELETE_TYPES = new Set([
  'deleteContentBackward',
  'deleteContentForward',
  'deleteWordBackward',
  'deleteWordForward',
]);

/**
 * Typing and deleting within a textblock are made here, from the range the browser reports it is
 * about to change, instead of by reading what the browser did to the DOM afterwards. ProseMirror
 * reads the DOM in a mutation callback, which Chrome can run in the middle of its own editing
 * command, before it has moved the caret behind the typed character: the next character then
 * landed in front of the previous one (`e found thatW`), most easily on the first edit after
 * loading, when everything is cold. Composition (IME), spell-check replacements, drops and the
 * rest still go through ProseMirror's own reading.
 */
/** Text typed (or dictated, or replayed) at `[from, to)`: input rules first, as ProseMirror's own typing does. */
export function typeInto(view: EditorView, from: number, to: number, data: string) {
  const deflt = () => {
    const tr = view.state.tr.insertText(data, from, to);
    // (The caret goes behind the typed text wherever it was before: the range is the browser's.)
    tr.setSelection(TextSelection.near(tr.doc.resolve(tr.mapping.map(to, 1))));
    return tr.scrollIntoView();
  };
  if (!view.someProp('handleTextInput', (f) => f(view, from, to, data, deflt))) {
    view.dispatch(deflt());
  }
}

export function handleBeforeInput(view: EditorView, event: InputEvent): boolean {
  if (view.composing || event.isComposing || !view.editable) return false;
  const insert = event.inputType === 'insertText';
  if (!insert && !DELETE_TYPES.has(event.inputType)) return false;
  const data = event.data ?? '';
  if (insert && (data === '' || /[\r\n]/.test(data))) return false;
  const ranges = typeof event.getTargetRanges === 'function' ? event.getTargetRanges() : [];
  let from: number;
  let to: number;
  try {
    if (ranges.length === 1) {
      const range = ranges[0]!;
      from = view.posAtDOM(range.startContainer, range.startOffset);
      to = view.posAtDOM(range.endContainer, range.endOffset);
    } else if (ranges.length === 0 && view.state.selection instanceof TextSelection) {
      ({ from, to } = view.state.selection);
    } else return false;
    const doc = view.state.doc;
    if (from > to) [from, to] = [to, from];
    const $from = doc.resolve(from);
    if (!$from.parent.inlineContent || !$from.sameParent(doc.resolve(to))) return false;
  } catch {
    return false;
  }
  if (!insert && from === to) return false;
  event.preventDefault();
  if (insert) {
    typeInto(view, from, to, data);
  } else {
    const tr = view.state.tr.delete(from, to);
    tr.setSelection(TextSelection.near(tr.doc.resolve(tr.mapping.map(from))));
    view.dispatch(tr.scrollIntoView());
  }
  return true;
}

/** What the editor's element carries outside production builds, for tests and browser checks. */
export type EditorDebugElement = HTMLElement & { __md?: { view: EditorView; core: EditorCore } };

/** Keeps every scrolled ancestor of `el` where it is for `ms`, unless the person scrolls or types. */
function holdScroll(el: HTMLElement, ms: number) {
  const held: [Element, number][] = [];
  for (let node = el.parentElement; node; node = node.parentElement) {
    if (node.scrollTop > 0) held.push([node, node.scrollTop]);
  }
  if (held.length === 0) return;
  const restore = () => {
    for (const [node, top] of held) if (node.scrollTop !== top) node.scrollTop = top;
  };
  const doc = el.ownerDocument;
  const events = ['wheel', 'touchstart', 'keydown', 'pointerdown'] as const;
  const stop = () => {
    clearInterval(timer);
    clearTimeout(end);
    for (const name of events) doc.removeEventListener(name, stop, true);
  };
  const timer = setInterval(restore, 16);
  const end = setTimeout(stop, ms);
  for (const name of events) doc.addEventListener(name, stop, { capture: true, passive: true });
}

/** How long a hit opened by the book search is kept in view while its section lays out. */
const REVEAL_SETTLE_MS = 1000;

/** The nearest ancestor of `element` that scrolls vertically. */
function scrollParent(element: HTMLElement): HTMLElement | null {
  for (let node = element.parentElement; node; node = node.parentElement) {
    const { overflowY } = getComputedStyle(node);
    if ((overflowY === 'auto' || overflowY === 'scroll') && node.scrollHeight > node.clientHeight)
      return node;
  }
  return null;
}

export class EditorController {
  readonly host: AtomHost;
  readonly core: EditorCore;
  readonly view: EditorView;
  private props: ControllerProps;
  private tracked: TrackedHighlight[];
  /** Texts handed to `onChange` that the owner may not have passed back as `value` yet. */
  private pending: string[] = [];
  private paintFrame: number | null = null;
  private selectionFrame: number | null = null;
  private stopRevealing: (() => void) | null = null;
  private unpaint: (() => void) | null = null;
  private decoVersion = 0;
  private deferred: string | null = null;
  private repaintAfterCompose = false;
  private destroyed = false;
  private readonly custom = supportsCustomHighlights();
  private readonly firstHeadingLevel = () => this.props.firstHeadingLevel;
  private readonly commands: Record<EditorCommandId | WriteInsertId, Command>;
  /** The formatting toolbar's listeners (issue #487): told after every change of state. */
  private readonly listeners = new Set<() => void>();

  constructor(container: HTMLElement, props: ControllerProps, host: AtomHost) {
    this.props = props;
    this.host = host;
    this.tracked = trackedFrom(props.highlights, props.value.length);
    const callbacks: EditorCallbacks = {
      onFlush: () => this.props.onFlush(),
      onEditInSource: (pos) => this.editInSource(pos),
      onCitation: (label, pos) => {
        const signature = clusterSignature(label.split(', ').filter(Boolean));
        if (signature && this.host.resolves(signature)) {
          this.host.onCitationClick?.(signature, this.core.model.posToSrc(pos, 'start'));
        }
      },
      requestLink: (current) => this.props.requestLink(current),
      requestCitation: () => (this.props.readOnly ? undefined : this.props.requestCitation),
      firstHeadingLevel: this.firstHeadingLevel,
    };
    this.commands = {
      ...editorCommands(callbacks),
      ...writeInsertCommands((pos, from, to) => this.revealInSource(pos, from, to)),
    };
    const plugins: Plugin[] = [
      ...buildPlugins(callbacks, props.placeholder),
      highlightDecorations(() => ({
        tracked: this.tracked,
        focusedId: this.props.focusedId,
        model: this.core.model,
        enabled: !this.custom,
        version: this.decoVersion,
      })),
    ];
    this.core = new EditorCore(props.value, plugins);
    host.onEditInSource = (pos) => this.editInSource(pos);
    host.onCitationClick = props.onCitationClick;
    host.sourceStart = (pos) => this.core.model.posToSrc(pos, 'start');
    host.statuses = props.statuses ?? null;
    host.setCitations(
      new Map(props.citations.map((citation) => [citation.id, citation])),
      props.sourceNames,
      props.rendering,
    );

    this.view = new EditorView(container, {
      state: this.core.state,
      dispatchTransaction: (tr) => this.dispatch(tr),
      editable: () => !this.props.readOnly,
      attributes: () => ({
        role: 'textbox',
        'aria-multiline': 'true',
        'aria-label': this.props.ariaLabel,
        ...(this.props.readOnly ? { 'aria-readonly': 'true' } : {}),
        class: 'md-editor text-sm text-foreground',
        'data-markdown-root': '',
        spellcheck: 'true',
        // ProseMirror says translate="no"; prose is exactly what translation is for.
        translate: 'yes',
        // Grammar and writing helpers that rewrite the DOM of a contenteditable put their own markup
        // into the text; this is a plain-text-backed editor, they are not welcome in it.
        'data-gramm': 'false',
        'data-gramm_editor': 'false',
        'data-enable-grammarly': 'false',
        'data-lt-active': 'false',
      }),
      nodeViews: nodeViews(host),
      clipboardTextParser: (text, $context, plain) => parseClipboardText(text, $context, plain),
      clipboardTextSerializer: (slice) => sliceToMarkdown(slice),
      transformPastedHTML: cleanPastedHtml,
      transformPasted: (slice, view) =>
        pastedHeadings(containerSafe(slice, view.state.selection.$from), this.firstHeadingLevel),
      handlePaste: (view, event) => {
        // Plain text (no HTML): ProseMirror opens the slice as far as it can, which folds a pasted
        // heading into the paragraph at the caret; blocks that began on a new line stay blocks.
        const data = event.clipboardData;
        const text = data?.getData('text/plain');
        if (!text || data?.getData('text/html')) return false;
        if (view.state.selection.$from.parent.type.spec.code) return false;
        return pasteBlocks(view, pastedHeadings(markdownSlice(text), this.firstHeadingLevel));
      },
      handleDOMEvents: {
        beforeinput: (view, event) => handleBeforeInput(view, event as InputEvent),
        drop: (_view, event) => {
          // Files dropped on the page would open in the tab, or be inserted as pictures: neither.
          const transfer = (event as DragEvent).dataTransfer;
          if (
            transfer &&
            (transfer.files.length > 0 || Array.from(transfer.types).includes('Files'))
          ) {
            event.preventDefault();
            return true;
          }
          return false;
        },
        blur: () => {
          // Leaving the editor changes nothing in the draft or in the document (text typed as
          // `$x$` stays literal until the section is read again): it only asks for a save.
          this.props.onFlush();
          return false;
        },
        click: (_view, event) => {
          this.handleClick(event);
          return false;
        },
        compositionend: () => {
          // What waited for the composition to end.
          setTimeout(() => this.afterComposition(), 0);
          return false;
        },
      },
    });

    keepReactOutOfTheEditor(this.view.dom);
    // Browser checks and route tests drive the editor through this (stripped from production builds).
    if (!import.meta.env.PROD)
      (this.view.dom as EditorDebugElement).__md = { view: this.view, core: this.core };
    const initial = props.initialSelection?.() ?? null;
    if (initial) {
      // (An upgrade leaves the scroll alone: the selection is already where the person put it.)
      this.placeSelection(initial.from, initial.to, initial.reveal ?? !initial.focus);
      // Replacing read-only text that had a selection: take focus so the selection stays visible,
      // unless the person has meanwhile moved to something else (a comment box).
      const active = container.ownerDocument.activeElement;
      if (
        initial.focus &&
        (!active || active === container.ownerDocument.body || active.contains(container))
      ) {
        // Focusing a contenteditable (and the selection it sets) may scroll the caret into view, a
        // moment later; the text has not moved and must not: hold the scroll position until the
        // focus has settled, unless the person scrolls meanwhile.
        holdScroll(container, 200);
        this.view.focus();
      }
    }
    if (props.initialInput && props.initialInput.length > 0) {
      const keys = props.initialInput;
      this.view.focus();
      // (After the component has handed the editor its props once: the draft it still holds is the
      // one from before these keys, and would replace them.)
      queueMicrotask(() => {
        if (!this.destroyed) this.replay(keys);
      });
    }
    this.schedulePaint();
    this.publishSelection();
  }

  /** Keys typed before the editor existed, put in as if typed now: text, Enter and Backspace. */
  private replay(keys: readonly string[]) {
    const { view } = this;
    for (const key of keys) {
      if (key === 'Enter' || key === 'Backspace') {
        const event = new KeyboardEvent('keydown', { key, bubbles: true, cancelable: true });
        if (view.someProp('handleKeyDown', (f) => f(view, event))) continue;
        const { selection } = view.state;
        if (key === 'Backspace' && selection.empty && selection.$from.parentOffset > 0) {
          view.dispatch(view.state.tr.delete(selection.from - 1, selection.from));
        }
      } else {
        const { from, to } = view.state.selection;
        typeInto(view, from, to, key);
      }
    }
  }

  // ---- props -----------------------------------------------------------------------------

  setProps(next: ControllerProps) {
    const previous = this.props;
    this.props = next;
    this.host.onCitationClick = next.onCitationClick;
    if (
      next.citations !== previous.citations ||
      next.sourceNames !== previous.sourceNames ||
      next.rendering !== previous.rendering
    ) {
      this.host.setCitations(
        new Map(next.citations.map((citation) => [citation.id, citation])),
        next.sourceNames,
        next.rendering,
      );
    }
    if (next.readOnly !== previous.readOnly) {
      this.view.setProps({ editable: () => !this.props.readOnly });
      this.notify();
    }

    if (next.value !== this.core.text) {
      if (this.pending.includes(next.value)) {
        // A text this editor produced, handed back late: the editor already has newer text.
      } else {
        this.replaceContent(next.value);
      }
    } else {
      this.pending = [];
    }
    // After the text is in: the chips' offsets are read from the editor as it now stands.
    if (next.statuses !== previous.statuses) this.host.setStatuses(next.statuses ?? null);

    const highlightsChanged = next.highlights !== previous.highlights;
    // A new set of ranges (comments loaded, a card filtered out) or another focused card is drawn at
    // once, not a frame later: the card the user just focused should not wait for its highlight.
    if (highlightsChanged && !trackedMatches(this.tracked, next.highlights)) {
      this.tracked = trackedFrom(next.highlights, this.core.text.length);
      this.paintNow();
    } else if (next.focusedId !== previous.focusedId) {
      this.paintNow();
    }
  }

  /** The citation picker at the selection (the editor menu's "Insert citation"). */
  cite(): boolean {
    const request = this.props.readOnly ? undefined : this.props.requestCitation;
    return citeCommand(() => request)(this.view.state, (tr) => this.view.dispatch(tr), this.view);
  }

  focus() {
    this.view.focus();
  }

  /**
   * Runs the command `id` (the one its keys run) on the selection, with the focus in the text;
   * false when it does nothing there (read-only, a heading in a list ...).
   */
  run(id: EditorCommandId): boolean {
    if (this.props.readOnly && id !== 'editor.save') return false;
    this.view.focus();
    return this.commands[id](this.view.state, (tr) => this.view.dispatch(tr), this.view);
  }

  /**
   * Runs the formatting command `id` (the toolbar's, the palette's and - for those with one - its
   * key's) on the selection, with the focus in the text; false when it does nothing there.
   */
  format(id: FormatId): boolean {
    if (this.props.readOnly) return false;
    const command = this.commands[id];
    this.view.focus();
    return command(this.view.state, (tr) => this.view.dispatch(tr), this.view);
  }

  /** What the formatting toolbar shows for the selection now. */
  formatState(): FormatState {
    return writeFormatState(
      this.view.state,
      this.commands,
      this.props.firstHeadingLevel,
      this.props.readOnly,
    );
  }

  /** Calls `listener` after every change of the editor's document or selection. */
  subscribe(listener: () => void): () => void {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  }

  private notify() {
    for (const listener of this.listeners) listener();
  }

  /** Opens the Source view on `[from, to)` of the source of the atom at `pos` (a new formula's placeholder). */
  private revealInSource(pos: number, from: number, to: number) {
    const node = this.core.state.doc.nodeAt(pos);
    if (!node || !node.isAtom) return;
    const start = this.core.model.posToSrc(pos, 'start');
    this.props.onEditInSource({ from: start + from, to: start + to });
  }

  /** Selects `[from, to)` of the source and scrolls it into view (the book search's hit). */
  select(from: number, to: number) {
    this.placeSelection(from, to, true);
    this.scheduleSelection();
    this.keepRevealed();
  }

  /**
   * A section just opened is still laying out (its text, figures and formulas take their height
   * after the selection is placed), so the scroll of `placeSelection` can land short: the start of
   * the selection is put a third down the view again while the editor grows, for at most `REVEAL_SETTLE_MS`, until the
   * user scrolls, clicks or types.
   */
  private keepRevealed() {
    this.stopRevealing?.();
    const centre = () => {
      if (this.destroyed) return;
      const scroller = scrollParent(this.view.dom);
      if (!scroller) return;
      let top: number;
      try {
        top = this.view.coordsAtPos(this.view.state.selection.from).top;
      } catch {
        return; // (not laid out: jsdom)
      }
      const box = scroller.getBoundingClientRect();
      scroller.scrollTop += top - box.top - scroller.clientHeight / 3;
    };
    const frame = requestAnimationFrame(centre);
    const observer = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(centre);
    observer?.observe(this.view.dom);
    const events = ['wheel', 'pointerdown', 'keydown', 'touchstart'] as const;
    const stop = () => {
      cancelAnimationFrame(frame);
      observer?.disconnect();
      clearTimeout(timer);
      for (const name of events) window.removeEventListener(name, stop, true);
      if (this.stopRevealing === stop) this.stopRevealing = null;
    };
    const timer = setTimeout(stop, REVEAL_SETTLE_MS);
    for (const name of events) window.addEventListener(name, stop, true);
    this.stopRevealing = stop;
  }

  destroy() {
    this.destroyed = true;
    this.listeners.clear();
    if (this.paintFrame !== null) cancelAnimationFrame(this.paintFrame);
    if (this.selectionFrame !== null) cancelAnimationFrame(this.selectionFrame);
    this.stopRevealing?.();
    this.unpaint?.();
    this.unpaint = null;
    this.view.destroy();
  }

  // ---- edits -------------------------------------------------------------------------------

  private dispatch(tr: Transaction) {
    if (this.destroyed) return;
    const before = this.core.text;
    const applied = this.core.apply(tr);
    if (!applied.ok) {
      this.props.onRefused();
      this.redraw();
      return;
    }
    this.view.updateState(applied.state);
    this.notify();
    if (applied.docChanged) {
      if (applied.changes.length > 0 && this.tracked.length > 0)
        this.tracked = mapTracked(this.tracked, applied.changes);
      if (applied.text !== before) {
        this.pending.push(applied.text);
        if (this.pending.length > 8) this.pending.shift();
        this.props.onChange(applied.text);
      }
      if (this.tracked.length > 0) this.props.onHighlightsMapped(trackedPositions(this.tracked));
      this.schedulePaint();
    }
    if (tr.selectionSet || applied.docChanged) this.scheduleSelection();
  }

  /** Brings the DOM back in line with the state after a refused edit the browser had already shown. */
  private redraw() {
    // A new `nodeViews` object makes ProseMirror draw the whole document again from the state.
    this.view.setProps({ nodeViews: nodeViews(this.host) });
  }

  /** The server's (or the other view's) text replaces everything; nothing of it enters the undo history. */
  private replaceContent(value: string) {
    if (this.view.composing) {
      this.deferred = value;
      return;
    }
    const selection = this.core.state.selection;
    const from = this.core.model.posToSrc(selection.from, 'start');
    const to = this.core.model.posToSrc(selection.to, 'end');
    this.pending = [];
    const state = this.core.reset(value);
    this.view.updateState(state);
    this.tracked = trackedFrom(this.props.highlights, value.length);
    this.placeSelection(from, to);
    this.notify();
    this.schedulePaint();
    this.scheduleSelection();
  }

  private afterComposition() {
    if (this.destroyed) return;
    if (this.deferred !== null && this.deferred !== this.core.text) {
      const value = this.deferred;
      this.deferred = null;
      this.replaceContent(value);
    }
    this.deferred = null;
    if (this.repaintAfterCompose) {
      this.repaintAfterCompose = false;
      this.schedulePaint();
    }
  }

  private placeSelection(fromSrc: number, toSrc: number, reveal = false) {
    const { model } = this.core;
    const doc = this.core.state.doc;
    const clamp = (pos: number) => Math.max(0, Math.min(pos, doc.content.size));
    const a = clamp(model.srcToPos(fromSrc, 'start'));
    const b = clamp(model.srcToPos(toSrc, 'end'));
    let selection: Selection;
    try {
      selection = TextSelection.between(doc.resolve(Math.min(a, b)), doc.resolve(Math.max(a, b)));
    } catch {
      selection = Selection.atStart(doc);
    }
    const tr = this.core.state.tr.setSelection(selection);
    const applied = this.core.apply(reveal ? tr.scrollIntoView() : tr);
    if (applied.ok) {
      this.view.updateState(applied.state);
      this.notify();
    }
  }

  private editInSource(pos: number) {
    const node = this.core.state.doc.nodeAt(pos);
    if (!node) return;
    const { model } = this.core;
    this.props.onEditInSource({
      from: model.posToSrc(pos, 'start'),
      to: model.posToSrc(pos + node.nodeSize, 'end'),
    });
  }

  // ---- figures (issue #187) ------------------------------------------------------------------

  /**
   * Places a figure as a paragraph of its own after the block that holds the selection (in place
   * of that block when it is an empty paragraph), and selects it.
   */
  insertFigure(key: string, caption: string): boolean {
    if (this.props.readOnly) return false;
    const { state } = this.view;
    const atom = schema.nodes['atom_block']!.create({
      source: placementSource(key, caption),
      kind: 'figure',
      label: cleanCaption(caption),
    });
    const $from = state.selection.$from;
    const tr = state.tr;
    let at: number;
    const top = $from.depth > 0 ? $from.node(1) : null;
    if (state.selection instanceof NodeSelection && $from.depth === 0) {
      at = state.selection.to; // a selected block (another figure): the new one goes after it
      tr.insert(at, atom);
    } else if (top && top.type.name === 'paragraph' && top.content.size === 0) {
      at = $from.before(1);
      tr.replaceWith(at, at + top.nodeSize, atom);
    } else {
      at = $from.depth > 0 ? $from.after(1) : state.selection.from;
      tr.insert(at, atom);
    }
    tr.setSelection(NodeSelection.create(tr.doc, at)).scrollIntoView();
    this.view.dispatch(tr);
    this.view.focus();
    return true;
  }

  /** Puts a `[fig:key]` reference at the selection (not in code). */
  insertFigureReference(key: string): boolean {
    if (this.props.readOnly) return false;
    const { state } = this.view;
    const { $from } = state.selection;
    if (!$from.parent.isTextblock || $from.parent.type.spec.code) return false;
    const before = this.core.model.text.slice(
      0,
      this.core.model.posToSrc(state.selection.from, 'start'),
    );
    const atom = schema.nodes['atom_inline']!.create({
      source: referenceSource(key),
      kind: 'figref',
      label: figrefLabel(key, startsSentence(before)),
    });
    this.view.dispatch(state.tr.replaceSelectionWith(atom).scrollIntoView());
    this.view.focus();
    return true;
  }

  /**
   * Sets the caption written in the figure placement at editor position `pos` (cleaned as the
   * engine stores captions); a caption that would print the same changes nothing.
   */
  setFigureCaption(pos: number, caption: string) {
    const node = this.view.state.doc.nodeAt(pos);
    if (!node || node.type.name !== 'atom_block' || node.attrs['kind'] !== 'figure') return;
    const placed = lonePlacement(node.attrs['source'] as string);
    if (!placed || cleanCaption(caption) === cleanCaption(placed.caption)) return;
    this.view.dispatch(
      this.view.state.tr.setNodeMarkup(pos, undefined, {
        ...node.attrs,
        source: placementSource(placed.key, caption),
        label: cleanCaption(caption),
      }),
    );
  }

  // ---- highlights and selection -------------------------------------------------------------

  private handleClick(event: MouseEvent) {
    let ids: string[];
    if (this.custom) {
      const selection = document.getSelection();
      ids =
        !selection || selection.isCollapsed
          ? highlightIdsAtPoint(this.view.dom, event.clientX, event.clientY, event.target)
          : [];
    } else {
      ids = anchorIdsAt(event.target);
    }
    if (ids.length > 0) this.props.onHighlightClick(ids);
  }

  schedulePaint() {
    if (this.paintFrame !== null || this.destroyed) return;
    this.paintFrame = requestAnimationFrame(() => {
      this.paintFrame = null;
      this.paint();
    });
  }

  private paintNow() {
    if (this.paintFrame !== null) {
      cancelAnimationFrame(this.paintFrame);
      this.paintFrame = null;
    }
    this.paint();
  }

  private paint() {
    if (this.destroyed) return;
    // Never touch the DOM (decorations) or the registry while text is being composed.
    if (this.view.composing) {
      this.repaintAfterCompose = true;
      return;
    }
    if (this.custom) {
      this.unpaint?.();
      const located = locateHighlights(this.view, this.core.model, this.tracked);
      this.unpaint = paintHighlights(this.view.dom, located, this.props.focusedId);
    } else {
      this.decoVersion += 1;
      this.view.updateState(this.view.state);
    }
  }

  private scheduleSelection() {
    if (this.selectionFrame !== null || this.destroyed) return;
    this.selectionFrame = requestAnimationFrame(() => {
      this.selectionFrame = null;
      this.publishSelection();
    });
  }

  private publishSelection() {
    if (this.destroyed) return;
    const { model, state } = this.core;
    const { selection } = state;
    const from = model.posToSrc(selection.from, 'start');
    const to = selection.empty ? from : model.posToSrc(selection.to, 'end');
    const head = selection.empty
      ? from
      : model.posToSrc(selection.head, selection.head === selection.from ? 'start' : 'end');
    const info = selectionInfo(model.text, from, Math.max(from, to), head);
    // One atom a click or the keyboard selected as a whole: an object, not text (issue #485).
    const atom =
      selection instanceof NodeSelection && selection.node.isAtom
        ? ((selection.node.attrs['kind'] as string | undefined) ?? selection.node.type.name)
        : undefined;
    this.props.onSelectionChange(atom ? { ...info, atom } : info);
  }

  /**
   * Client `y` of source offset `start`, from the block that holds it: for text in a block the
   * browser has not laid out (`content-visibility`), where a text range has no rectangle.
   */
  locateTop(start: number): number | null {
    const block = this.core.model.blockAt(start);
    if (!block) return null;
    const el = this.view.nodeDOM(block.pos);
    if (!(el instanceof HTMLElement)) return null;
    const rect = el.getBoundingClientRect();
    if (rect.height === 0 && rect.top === 0) return null;
    const fraction =
      block.end > block.start ? (start - block.start) / (block.end - block.start) : 0;
    return rect.top + Math.max(0, Math.min(1, fraction)) * rect.height;
  }

  /** Test and caller access to the current source offsets of the selection. */
  sourceSelection(): { from: number; to: number } {
    const { model, state } = this.core;
    const { selection } = state;
    const from = model.posToSrc(selection.from, 'start');
    return { from, to: selection.empty ? from : model.posToSrc(selection.to, 'end') };
  }
}
