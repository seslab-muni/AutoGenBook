import { create } from 'zustand';

import type { OutlineNodeUpdate, OutlineTreeReplace } from '@/api/types';

/**
 * Undo/redo history of the outline tree editor (issue #185), per project, for this tab only.
 * A field edit is undone with the opposite PATCH; a structural edit (insert, delete, move) by
 * putting the structure from before it back with `PUT /outline` - ids and titles only, so the
 * server keeps (or revives) every node with its content.
 */
export type OutlineHistoryEntry =
  | { kind: 'field'; nodeId: string; before: OutlineNodeUpdate; after: OutlineNodeUpdate }
  | { kind: 'structure'; before: OutlineTreeReplace; after: OutlineTreeReplace };

const LIMIT = 100;

interface OutlineHistoryState {
  past: Record<string, OutlineHistoryEntry[]>;
  future: Record<string, OutlineHistoryEntry[]>;
  record: (projectId: string, entry: OutlineHistoryEntry) => void;
  /** Moves the latest entry to the redo stack and returns it. */
  takeUndo: (projectId: string) => OutlineHistoryEntry | undefined;
  /** Moves the latest undone entry back to the undo stack and returns it. */
  takeRedo: (projectId: string) => OutlineHistoryEntry | undefined;
  clear: (projectId: string) => void;
}

export const useOutlineHistory = create<OutlineHistoryState>()((set, get) => ({
  past: {},
  future: {},
  record: (projectId, entry) =>
    set((state) => ({
      past: { ...state.past, [projectId]: [...(state.past[projectId] ?? []), entry].slice(-LIMIT) },
      future: { ...state.future, [projectId]: [] },
    })),
  takeUndo: (projectId) => {
    const past = get().past[projectId] ?? [];
    const entry = past.at(-1);
    if (!entry) return undefined;
    set((state) => ({
      past: { ...state.past, [projectId]: past.slice(0, -1) },
      future: { ...state.future, [projectId]: [...(state.future[projectId] ?? []), entry] },
    }));
    return entry;
  },
  takeRedo: (projectId) => {
    const future = get().future[projectId] ?? [];
    const entry = future.at(-1);
    if (!entry) return undefined;
    set((state) => ({
      future: { ...state.future, [projectId]: future.slice(0, -1) },
      past: { ...state.past, [projectId]: [...(state.past[projectId] ?? []), entry] },
    }));
    return entry;
  },
  clear: (projectId) =>
    set((state) => ({
      past: { ...state.past, [projectId]: [] },
      future: { ...state.future, [projectId]: [] },
    })),
}));
