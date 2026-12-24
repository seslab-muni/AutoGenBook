import { create } from 'zustand';

/**
 * The command palette's open state (issue #288): `null` while closed, else what its box holds.
 * As in VS Code the first character picks the mode: `>` commands, `?` the shortcut list, `%` the
 * search in the book, nothing go-to. Kept apart from
 * the palette itself, which loads lazily on first open.
 */
interface PaletteState {
  query: string | null;
  /** Counts the opens (a key while open counts too): the palette starts over on each. */
  opened: number;
  /**
   * What had the focus when the palette opened (for a click on the header's search field: what had
   * it before, `clickedFrom`): it gets it back when the palette closes.
   */
  returnFocus: HTMLElement | null;
  /** Where the palette opens: under the header's search field, or null (centred) without one. */
  anchor: { left: number; top: number; width: number } | null;
  /** Places the palette again (the window was resized). */
  reanchor: () => void;
  openPalette: (query: string) => void;
  setQuery: (query: string) => void;
  closePalette: () => void;
}

/** The header's search field, if one is on screen: the palette opens under it, whatever opened it. */
function fieldAnchor(): PaletteState['anchor'] {
  const field = document.querySelector<HTMLElement>('[data-command-field]');
  const box = field?.getBoundingClientRect();
  if (!box || box.width === 0) return null;
  // At least the field's width, at most 36rem, never past the window's edges.
  const margin = 16;
  const room = window.innerWidth - 2 * margin;
  const width = Math.min(room, Math.max(box.width, 576));
  const center = box.left + box.width / 2;
  const left = Math.min(Math.max(center - width / 2, margin), window.innerWidth - margin - width);
  return { left, top: box.bottom + 6, width };
}

/**
 * What had the focus when the header's search field was pressed (`rememberFocusBeforeClick`, from
 * its `pointerdown`, before the click moves the focus to the field - or, in Safari and Firefox on
 * macOS, to nothing). The palette that click opens gives the focus back there: to the text, the
 * outline row or the button the user was at, where they continue. Opened from the keyboard (the
 * field reached by Tab, a shortcut), the palette gives it back to what had it, the field included.
 */
let clickedFrom: { element: HTMLElement; at: number } | null = null;
/** A press older than this opened nothing (it was dragged away): it is not used. */
const CLICK_WINDOW_MS = 5_000;

export function rememberFocusBeforeClick(): void {
  const active = document.activeElement;
  clickedFrom =
    active instanceof HTMLElement && active !== document.body && !active.closest('[data-palette]')
      ? { element: active, at: Date.now() }
      : null;
}

/** Where the focus goes back when the palette closes (see `clickedFrom`). */
function focusToReturn(): HTMLElement | null {
  const from = clickedFrom;
  clickedFrom = null;
  if (from && Date.now() - from.at < CLICK_WINDOW_MS && from.element.isConnected) {
    return from.element;
  }
  const active = document.activeElement;
  if (!(active instanceof HTMLElement) || active.closest('[data-palette]')) return null;
  return active;
}

export const usePaletteStore = create<PaletteState>()((set) => ({
  query: null,
  opened: 0,
  returnFocus: null,
  anchor: null,
  reanchor: () => set({ anchor: fieldAnchor() }),
  openPalette: (query) =>
    set((state) => ({
      query,
      opened: state.opened + 1,
      anchor: fieldAnchor(),
      // Opened again while it fades out, the focus is still in the palette: keep where it came from.
      returnFocus: (state.query === null ? focusToReturn() : null) ?? state.returnFocus,
    })),
  setQuery: (query) => set({ query }),
  closePalette: () => set({ query: null }),
}));

/** The prefix of the commands mode. */
export const COMMANDS_PREFIX = '>';
/** The prefix of the shortcut list. */
export const SHORTCUTS_PREFIX = '?';
/** The prefix of the search in the book's text. */
export const SEARCH_PREFIX = '%';
