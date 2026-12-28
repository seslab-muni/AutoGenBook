import { useEffect, useMemo, useRef, useState, type RefObject } from 'react';
import type { EditorView } from '@codemirror/view';
import { useHotkeys } from '@tanstack/react-hotkeys';
import { toast } from 'sonner';

import { BINDINGS, shortcutKeys } from '@/features/commands/bindings';
import { useRegisterCommands } from '@/features/commands/registry';

import { useWriteSelection } from '@/features/editor/hooks/use-write-selection';
import { CodePointIndex, makeAnchor, type Anchor } from '@/features/editor/lib/anchors';
import { belongsToText, onPressOutside } from '@/features/editor/lib/acts-on-text';
import { trimRange } from '@/features/editor/lib/dom-source-selection';
import { useEditorSelectionStore } from '@/stores/editor-selection-store';
import { useTextSurfaceStore } from '@/stores/text-surface-store';
import type { MarginGeometry } from './geometry';
import { SelectionToolbar } from './selection-toolbar';
import { notAllowedReason, useProjectAccess } from '@/features/projects/access';

interface Box {
  top: number;
  bottom: number;
  left: number;
  right: number;
}

interface SelectionLayerProps {
  view: 'write' | 'source';
  /** The live draft (UTF-16 offsets index into it). */
  text: string;
  /** The scrolling text pane (Write) the DOM selection lives in. */
  region: HTMLElement | null;
  cmView: EditorView | null;
  geometry: MarginGeometry | null;
  /** The positioned pane the toolbar floats in; also where the shortcut is listened for. */
  paneRef: RefObject<HTMLDivElement | null>;
  /** The Write view is an editor that publishes its own selection (no need to read it from the DOM). */
  ownsSelection?: boolean;
  /** Commenting on a range is possible (false for LaTeX-only sections). */
  enabled: boolean;
  /** Located ranges of the cards currently shown, for "caret inside a highlight" (UTF-16 offsets). */
  highlights: readonly { id: string; kind: string; start: number; end: number; hidden: boolean }[];
  /** Commenting on the selection; absent for a role that may not comment (issue #341). */
  onComment?: ((anchor: Anchor) => void) | undefined;
  /** Focus the card of the highlight the caret is in. */
  onFocusThread: (id: string) => void;
  /** `Prompt…`: with the flag on and this supplied, the toolbar shows it. Gets the selected range. */
  onPrompt?: ((anchor: Anchor) => void) | undefined;
  /** A quick chip (`Add proof`, ...): likewise; sends at once for the selected range. */
  onChip?: ((chip: string, anchor: Anchor) => void) | undefined;
}

/**
 * Everything that follows the text selection, kept out of `ManuscriptSheet` on purpose: a
 * `selectionchange` re-renders only this component, never the sheet, so dragging a selection in the
 * rendered Markdown cannot disturb the DOM the selection lives in. Renders the floating toolbar
 * (hidden while the selection is blank, out of view, or dismissed with Escape) and handles the
 * comment shortcut (`selection.comment`, Ctrl+Shift+M): with a selection it starts a comment; with only a caret inside a highlight
 * it moves keyboard focus to that highlight's card.
 */
export function SelectionLayer({
  view,
  text,
  region,
  cmView,
  geometry,
  paneRef,
  ownsSelection = false,
  enabled,
  highlights,
  onComment,
  onFocusThread,
  onPrompt,
  onChip,
}: SelectionLayerProps) {
  const selection = useEditorSelectionStore((state) => state.selection);
  useWriteSelection(region, text, view === 'write' && !ownsSelection);

  const textRef = useRef(text);
  useEffect(() => {
    textRef.current = text;
  }, [text]);

  // The selection as a trimmed code-point range of the draft, or null when there is nothing worth commenting on.
  const range = useMemo(() => {
    if (!enabled || !selection || selection.from === selection.to) return null;
    const index = new CodePointIndex(text);
    const trimmed = trimRange(text, index.toUnit(selection.from), index.toUnit(selection.to));
    return trimmed ? { from: selection.from, to: selection.to, units: trimmed } : null;
  }, [enabled, selection, text]);
  const selectionKey = range ? `${view}:${range.from}:${range.to}` : null;
  const [dismissedKey, setDismissedKey] = useState<string | null>(null);
  // A dismissal is for that selection only: once it collapses or moves, selecting the same text
  // again brings the toolbar back.
  if (dismissedKey !== null && selectionKey !== dismissedKey) setDismissedKey(null);
  const [box, setBox] = useState<Box | null>(null);
  const [paneSize, setPaneSize] = useState({ width: 0, height: 0 });
  // An atom selected as a whole (a citation, a figure reference, a figure a click or the keyboard
  // selected) is an object, not text a person selected: no toolbar (issue #485). The shortcuts
  // still act on it.
  // Nor while a citation card is pinned or one of the Write view's forms at the text is open (the
  // link address, ...): a range left selected under a chip a click pinned keeps no bar beside it.
  const yielded = useTextSurfaceStore((state) => state.pinned || state.form);
  const visible =
    selectionKey !== null &&
    selectionKey !== dismissedKey &&
    selection?.atom === undefined &&
    !yielded;

  useEffect(() => {
    const pane = paneRef.current;
    if (!visible || !pane || !selection) return undefined;
    let frame: number | null = null;
    const measure = () => {
      frame = null;
      const paneRect = pane.getBoundingClientRect();
      setPaneSize({ width: paneRect.width, height: paneRect.height });
      let found: Box | null = null;
      if (view === 'source' && cmView) {
        const index = new CodePointIndex(textRef.current);
        try {
          const start = cmView.coordsAtPos(index.toUnit(selection.from), 1);
          const end = cmView.coordsAtPos(index.toUnit(selection.to), -1);
          if (start && end) {
            found = { top: start.top, bottom: end.bottom, left: start.left, right: end.right };
          }
        } catch {
          found = null;
        }
      } else {
        const domSelection = document.getSelection();
        const rects =
          domSelection && domSelection.rangeCount > 0
            ? Array.from(domSelection.getRangeAt(0).getClientRects())
            : [];
        if (rects.length > 0) {
          const first = rects[0]!;
          const last = rects[rects.length - 1]!;
          found = { top: first.top, bottom: last.bottom, left: first.left, right: last.right };
        }
      }
      // Unmeasurable, or scrolled out of the text pane's view: no bar rather than one in the wrong place.
      if (!found && paneRect.width === 0 && paneRect.height === 0) {
        // No layout engine at all (jsdom): there is nothing to measure, show the bar at the pane's corner.
        setBox({ top: 8, bottom: 8, left: 8, right: 8 });
        return;
      }
      const scroller = (geometry?.scrollEl ?? pane).getBoundingClientRect();
      if (!found || found.bottom < scroller.top || found.top > scroller.bottom) {
        setBox(null);
        return;
      }
      setBox({
        top: found.top - paneRect.top,
        bottom: found.bottom - paneRect.top,
        left: found.left - paneRect.left,
        right: found.right - paneRect.left,
      });
    };
    const schedule = () => {
      if (frame === null) frame = requestAnimationFrame(measure);
    };
    schedule();
    const scroller = geometry?.scrollEl;
    scroller?.addEventListener('scroll', schedule, { passive: true });
    window.addEventListener('resize', schedule);
    return () => {
      scroller?.removeEventListener('scroll', schedule);
      window.removeEventListener('resize', schedule);
      if (frame !== null) cancelAnimationFrame(frame);
    };
  }, [visible, selection, view, cmView, geometry, paneRef]);

  /** The selection as an anchor, or `null` (with a message) when it is too long to act on. */
  function selectedAnchor(verb: string): Anchor | null {
    if (!range) return null;
    const current = textRef.current;
    const index = new CodePointIndex(current);
    const from = index.toCp(range.units[0]);
    const to = index.toCp(range.units[1]);
    if (to - from > 20000) {
      toast.error(`Select a shorter passage to ${verb} (at most 20,000 characters).`);
      return null;
    }
    return makeAnchor(current, from, to);
  }

  function startComment() {
    const anchor = selectedAnchor('comment on');
    if (!anchor || !onComment) return;
    setDismissedKey(selectionKey);
    onComment(anchor);
  }

  function startPrompt() {
    const anchor = selectedAnchor('revise');
    if (!anchor || !onPrompt) return;
    setDismissedKey(selectionKey);
    onPrompt(anchor);
  }

  function sendChip(chip: string) {
    const anchor = selectedAnchor('revise');
    if (!anchor || !onChip) return;
    setDismissedKey(selectionKey);
    onChip(chip, anchor);
  }

  // What the Escape listener reads, behind a ref: it is attached once.
  const escapeRef = useRef({ visible, selectionKey });
  useEffect(() => {
    escapeRef.current = { visible, selectionKey };
  });
  // A press or focus outside the text (issue #506): the page beside the sheet, the editor's header,
  // the outline, the margin, the app's header, another window. The bar closes for this selection;
  // the selection itself stays (a click outside the editor does not change ProseMirror's), and the
  // bar comes back once the selection is made or changed again. The text itself, the bar, the
  // formatting row and its menus act on the selection: a press there keeps it (`ACTS_ON_TEXT`), as
  // does a press on a scrollbar. A drag that starts in the text and ends outside it never presses
  // outside.
  // Listened for as long as this selection would show the bar, also while it gives way to a
  // pinned card or a form: a press outside then still closes it for good.
  const due = selectionKey !== null && selectionKey !== dismissedKey;
  useEffect(() => {
    if (!due) return undefined;
    const text = () =>
      view === 'source'
        ? (cmView?.dom ?? null)
        : (region?.querySelector('.md-editor') ??
          region?.querySelector('[data-markdown-root]') ??
          null);
    const dismiss = () => {
      // No stale place for it to flash at when it comes back.
      setBox(null);
      setDismissedKey(escapeRef.current.selectionKey);
    };
    const inText = (target: EventTarget | null) => belongsToText(target, text());
    const onFocus = (event: FocusEvent) => {
      if (!inText(event.target)) dismiss();
    };
    // The window gave focus away (another window, the address bar); not to a frame inside the page
    // (an extension's bubble over the selection), which leaves the selection where it was.
    let blurTimer: number | undefined;
    const onBlur = () => {
      window.clearTimeout(blurTimer);
      blurTimer = window.setTimeout(() => {
        if (!(document.activeElement instanceof HTMLIFrameElement)) dismiss();
      }, 0);
    };
    // The selection the press found: a drag from beside the text into it makes a new one, which
    // keeps its bar.
    const stopPresses = onPressOutside(inText, () => {
      const key = escapeRef.current.selectionKey;
      return () => {
        // Only the selection the press found closes (and loses its place).
        if (key !== escapeRef.current.selectionKey) return;
        setBox(null);
        setDismissedKey(key);
      };
    });
    document.addEventListener('focusin', onFocus, true);
    window.addEventListener('blur', onBlur);
    return () => {
      stopPresses();
      window.clearTimeout(blurTimer);
      document.removeEventListener('focusin', onFocus, true);
      window.removeEventListener('blur', onBlur);
    };
  }, [due, view, cmView, region]);
  // Closed for this selection: a new press in the text is a new selection, even of the same words.
  const closed = dismissedKey !== null;
  useEffect(() => {
    if (!closed) return undefined;
    const text =
      view === 'source'
        ? (cmView?.dom ?? null)
        : (region?.querySelector('.md-editor') ?? region?.querySelector('[data-markdown-root]'));
    if (!text) return undefined;
    const reopen = () => setDismissedKey(null);
    // On letting go: the press has made its selection by then (no flash of the bar before it).
    text.addEventListener('pointerup', reopen);
    return () => text.removeEventListener('pointerup', reopen);
  }, [closed, view, cmView, region]);
  const { can, role } = useProjectAccess();
  // `useHotkeys` hands the listener the callbacks of the latest render.
  const comment = () => {
    if (selection && selection.from !== selection.to && onComment) {
      startComment();
      return;
    }
    if (selection) {
      const unit = new CodePointIndex(text).toUnit(selection.from);
      const hit = highlights.find(
        (highlight) =>
          !highlight.hidden &&
          highlight.kind !== 'draft' &&
          highlight.start <= unit &&
          unit <= highlight.end,
      );
      if (hit) {
        onFocusThread(hit.id);
        return;
      }
    }
    toast.message(
      'Select the text to comment on, or put the caret inside a highlight to jump to its card.',
    );
  };
  const prompt = () => {
    if (selection && selection.from !== selection.to) startPrompt();
    else toast.message('Select the text to prompt the copilot about.');
  };
  // Keys anywhere in the pane, the editors included (their keymaps do not take these): listened for
  // on the pane in the capture phase, so no handler inside it can stop them first. Only the
  // browser's own action is stopped; the event still goes on.
  useHotkeys(
    [
      ...shortcutKeys('selection.comment').map((hotkey) => ({ hotkey, callback: comment })),
      ...shortcutKeys('selection.prompt').map((hotkey) => ({
        hotkey,
        callback: prompt,
        options: { enabled: Boolean(onPrompt) },
      })),
    ],
    { target: paneRef, capture: true, stopPropagation: false, ignoreInputs: false },
  );
  // The same two as commands (issue #289): the palette gives the focus back to the text first, so
  // they act on the selection the author left.
  useRegisterCommands([
    {
      id: 'selection.comment',
      title: BINDINGS['selection.comment'].title,
      group: 'Editor',
      keywords: ['note', 'review'],
      disabledReason: !enabled
        ? 'Comments are on Markdown text only.'
        : onComment
          ? undefined
          : notAllowedReason(role),
      run: comment,
    },
    {
      id: 'selection.prompt',
      title: BINDINGS['selection.prompt'].title,
      group: 'Editor',
      keywords: ['ai', 'copilot', 'revise'],
      disabledReason: onPrompt
        ? undefined
        : !can.suggest
          ? notAllowedReason(role)
          : 'The copilot cannot revise this text.',
      run: prompt,
    },
  ]);
  useEffect(() => {
    const pane = paneRef.current;
    if (!pane) return undefined;
    const onKeyDown = (event: KeyboardEvent) => {
      const h = escapeRef.current;
      if (event.key === 'Escape' && h.visible && !event.defaultPrevented) {
        setDismissedKey(h.selectionKey);
      }
    };
    pane.addEventListener('keydown', onKeyDown);
    return () => pane.removeEventListener('keydown', onKeyDown);
  }, [paneRef]);

  const shown = visible && box !== null && Boolean(onComment || onPrompt);
  // The other surfaces over the text give way while it shows (`text-surface-store.ts`).
  const setToolbar = useTextSurfaceStore((state) => state.setToolbar);
  useEffect(() => {
    setToolbar(shown);
    return () => setToolbar(false);
  }, [shown, setToolbar]);

  if (!shown || box === null) return null;
  return (
    <SelectionToolbar
      rect={box}
      containerWidth={paneSize.width}
      containerHeight={paneSize.height}
      onComment={onComment ? startComment : undefined}
      onPrompt={onPrompt ? startPrompt : undefined}
      onChip={onChip ? sendChip : undefined}
    />
  );
}
