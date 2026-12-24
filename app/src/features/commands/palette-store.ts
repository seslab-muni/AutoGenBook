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
   * What had the focus when the palette opened (for the header's search field: what had it before,
   * `lastWorkFocus`): it gets it back when the palette closes.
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
 * The last element focused outside the palette and the header's search field. A command run from
 * the field gives the focus back here, not to the field: to the text, the outline row or the
 * button the user was at, where they continue (a command that opens a dialog or popover moves the
 * focus into it on its own).
 */
let lastWorkFocus: HTMLElement | null = null;
if (typeof document !== 'undefined') {
  document.addEventListener('focusin', (event) => {
    const target = event.target;
    if (target instanceof HTMLElement && !target.closest('[data-palette], [data-command-field]')) {
      lastWorkFocus = target;
    }
  });
}

/** Where the focus goes back when the palette closes (see `lastWorkFocus`). */
function focusToReturn(): HTMLElement | null {
  const active = document.activeElement;
  if (!(active instanceof HTMLElement) || active.closest('[data-palette]')) return null;
  if (active.closest('[data-command-field]') && lastWorkFocus?.isConnected) return lastWorkFocus;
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
