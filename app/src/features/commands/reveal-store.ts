import { create } from 'zustand';

/** A place in a section's text to open: `[start, end)` in its `contentMarkdown` (UTF-16). */
export interface RevealRequest {
  nodeId: string;
  start: number;
  end: number;
  /** The words searched for: the open text is searched again for them (it may have moved on). */
  query: string;
  /** A passage found by the server search (#292): looked for as it is instead of the words. */
  passage?: string;
  /** When it was asked for: a request nobody took soon (a navigation refused) is dropped. */
  at: number;
}

/** How long a request waits for its section and editor. */
export const REVEAL_TTL_MS = 10_000;

/**
 * What the book search asks the open section to show (issue #291): the section's sheet selects the
 * range and scrolls it into view in the current view once its editor is there, then takes the
 * request back.
 */
interface RevealState {
  request: RevealRequest | null;
  reveal: (request: RevealRequest) => void;
  done: () => void;
}

export const useRevealStore = create<RevealState>()((set) => ({
  request: null,
  reveal: (request) => set({ request }),
  done: () => set({ request: null }),
}));
