import { create } from 'zustand';

/**
 * What is open over a section's text, in the Write view and the read-only view (issue #485): at
 * most one surface at a time over one piece of text (`docs/WEB_UI.md`, "Surfaces over the text").
 * The selection toolbar, a pinned citation card and the Write view's small forms (the link
 * address, a figure's caption, the citation picker) say here that they show. A peek on hover or
 * keyboard focus (a citation's card, a figure reference's picture) opens only while none of them
 * does, and one that shows closes when one opens; the toolbar gives way to a form.
 */
interface TextSurfaceState {
  /** The selection toolbar shows (a text range a person selected). */
  toolbar: boolean;
  /** A citation card is pinned (a click, a tap, Enter or Space on its chip). */
  pinned: boolean;
  /** One of the Write view's forms at the text is open (link, caption, citation picker). */
  form: boolean;
  setToolbar: (toolbar: boolean) => void;
  setPinned: (pinned: boolean) => void;
  setForm: (form: boolean) => void;
}

export const useTextSurfaceStore = create<TextSurfaceState>()((set) => ({
  toolbar: false,
  pinned: false,
  form: false,
  setToolbar: (toolbar) => set({ toolbar }),
  setPinned: (pinned) => set({ pinned }),
  setForm: (form) => set({ form }),
}));

/** A peek may not open now: the toolbar shows, a card is pinned or a form is open. */
export function usePeekBlocked(): boolean {
  return useTextSurfaceStore((state) => state.toolbar || state.pinned || state.form);
}
