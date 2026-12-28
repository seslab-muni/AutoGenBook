import { create } from 'zustand';
import { persist } from 'zustand/middleware';

/**
 * Client-only UI state that doesn't belong in TanStack Query (server state)
 * or route search params (shareable/URL state): pane visibility and the one
 * globally-open modal. Nothing from the API is ever copied in here.
 *
 * Theme is deliberately not here — it's owned by `next-themes` (see
 * `app/providers.tsx` and `components/layout/theme-toggle.tsx`), which
 * already persists it and drives the `sonner` toaster's theme.
 */
/** An export format card of the export dialog (its `export-card-*`). */
export type ExportFormat = 'markdown' | 'bib' | 'tex' | 'pdf' | 'docx';

export type ModalKind =
  | 'new-project'
  | 'settings'
  | 'sources'
  | 'export'
  | 'start-run'
  | 'run-history'
  | 'account'
  | 'review'
  // Issue #341: the project's owner and members.
  | 'members'
  // Issue #384: how the book's text came to be.
  | 'provenance'
  // Issue #459: the figures of the book and their text alternatives.
  | 'figures';

/** Default width (px) of the outline pane — matches the old fixed `lg:w-80`. */
export const DEFAULT_OUTLINE_WIDTH = 320;
export const MIN_OUTLINE_WIDTH = 240;
export const MAX_OUTLINE_WIDTH = 560;
/** How roomy the outline's rows are: `normal` (the default) or `dense` for long outlines. */
export type OutlineDensity = 'normal' | 'dense';

/** Default width (px) of the right pane (the margin workspace) beside the editor on wide screens. */
export const DEFAULT_MARGIN_WIDTH = 376;
export const MIN_MARGIN_WIDTH = 300;
export const MAX_MARGIN_WIDTH = 640;

interface UiState {
  outlineOpen: boolean;
  /** The right column (the margin workspace) is open - the wide-screen preference. */
  marginOpen: boolean;
  /** Narrow screens show the right column as an overlay instead; this is its (unpersisted) open state. */
  rightOverlayOpen: boolean;
  outlineWidth: number;
  outlineDensity: OutlineDensity;
  /** Width of the right pane in the side-by-side layout; the narrow-screen side sheet keeps the default. */
  marginWidth: number;
  activeModal: ModalKind | null;
  /** The source whose bibliographic record the sources dialog opens on (issue #176's bibliography). */
  recordSourceId: string | null;
  /** The format the export dialog opens on (its card takes the focus); the palette's Export. */
  exportFormat: ExportFormat | null;
  /** The figure the Figures dialog opens on (the export dialog's alt-text warning). */
  figureKey: string | null;
  toggleOutline: () => void;
  toggleMargin: () => void;
  setRightOverlayOpen: (open: boolean) => void;
  setOutlineWidth: (width: number) => void;
  setOutlineDensity: (density: OutlineDensity) => void;
  setMarginWidth: (width: number) => void;
  openModal: (modal: ModalKind) => void;
  closeModal: () => void;
  /** Opens the sources dialog on one source's record editor. */
  openSourceRecord: (sourceId: string) => void;
  closeSourceRecord: () => void;
  openExport: (format: ExportFormat) => void;
  clearExportFormat: () => void;
  /** Opens the Figures dialog on one figure. */
  openFigure: (figureKey: string) => void;
}

/** What is kept across reloads. */
interface PersistedUi {
  outlineOpen: boolean;
  marginOpen: boolean;
  outlineWidth: number;
  outlineDensity: OutlineDensity;
  marginWidth: number;
}

export const useUiStore = create<UiState>()(
  persist(
    (set) => ({
      outlineOpen: true,
      marginOpen: true,
      rightOverlayOpen: false,
      outlineWidth: DEFAULT_OUTLINE_WIDTH,
      outlineDensity: 'normal',
      marginWidth: DEFAULT_MARGIN_WIDTH,
      activeModal: null,
      recordSourceId: null,
      exportFormat: null,
      figureKey: null,
      toggleOutline: () => set((state) => ({ outlineOpen: !state.outlineOpen })),
      toggleMargin: () => set((state) => ({ marginOpen: !state.marginOpen })),
      setRightOverlayOpen: (rightOverlayOpen) => set({ rightOverlayOpen }),
      setOutlineWidth: (width) =>
        set({
          outlineWidth: Math.min(MAX_OUTLINE_WIDTH, Math.max(MIN_OUTLINE_WIDTH, width)),
        }),
      setOutlineDensity: (outlineDensity) => set({ outlineDensity }),
      setMarginWidth: (width) =>
        set({
          marginWidth: Math.min(MAX_MARGIN_WIDTH, Math.max(MIN_MARGIN_WIDTH, width)),
        }),
      openModal: (modal) => set({ activeModal: modal, exportFormat: null, figureKey: null }),
      closeModal: () =>
        set({ activeModal: null, recordSourceId: null, exportFormat: null, figureKey: null }),
      openSourceRecord: (sourceId) => set({ activeModal: 'sources', recordSourceId: sourceId }),
      closeSourceRecord: () => set({ recordSourceId: null }),
      openExport: (format) => set({ activeModal: 'export', exportFormat: format }),
      clearExportFormat: () => set({ exportFormat: null }),
      openFigure: (figureKey) => set({ activeModal: 'figures', exportFormat: null, figureKey }),
    }),
    {
      name: 'autogenbook-ui',
      version: 1,
      // v0 stored `copilotOpen` (the right column's wide-screen state) and `rightPane`
      // (`margin | copilot`, from when the legacy copilot drawer shared the column). The drawer is
      // gone: keep the open/closed preference under its new name and drop the switch.
      migrate: (persisted) => {
        const {
          copilotOpen,
          rightPane: _rightPane,
          ...rest
        } = (persisted ?? {}) as Record<string, unknown>;
        void _rightPane;
        return {
          ...rest,
          ...(typeof copilotOpen === 'boolean' && rest['marginOpen'] === undefined
            ? { marginOpen: copilotOpen }
            : {}),
        } as unknown as PersistedUi;
      },
      // Only pane visibility/size is worth remembering across reloads; `activeModal`
      // always starts closed.
      partialize: (state) => ({
        outlineOpen: state.outlineOpen,
        marginOpen: state.marginOpen,
        outlineWidth: state.outlineWidth,
        outlineDensity: state.outlineDensity,
        marginWidth: state.marginWidth,
      }),
    },
  ),
);

export const useOutlineOpen = (): boolean => useUiStore((state) => state.outlineOpen);
export const useOutlineWidth = (): number => useUiStore((state) => state.outlineWidth);
/** Anything but `dense` (an old or edited stored value too) reads as normal. */
export const useOutlineDensity = (): OutlineDensity =>
  useUiStore((state) => (state.outlineDensity === 'dense' ? 'dense' : 'normal'));

/** Switches the outline between normal and dense rows (a plain action, e.g. for a command). */
export function toggleOutlineDensity(): void {
  const { outlineDensity, setOutlineDensity } = useUiStore.getState();
  setOutlineDensity(outlineDensity === 'dense' ? 'normal' : 'dense');
}
export const useMarginWidth = (): number => useUiStore((state) => state.marginWidth);
export const useActiveModal = (): ModalKind | null => useUiStore((state) => state.activeModal);
