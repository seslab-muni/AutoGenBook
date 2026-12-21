import { create } from 'zustand';

/** A place in a section's text to open: `[start, end)` in its `contentMarkdown` (UTF-16). */
export interface RevealRequest {
  nodeId: string;
  start: number;
  end: number;
}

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
