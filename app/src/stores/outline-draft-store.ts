import { create } from 'zustand';

import type { OutlineDraftWarning } from '@/api/types';
import type { DraftChoices, DraftRow } from '@/features/outline/draft';

/**
 * The outline draft of each project in this tab (issue #185): the composer's text, the parsed and
 * diffed rows, the version they were diffed against (`If-Match` on Apply), and the user's choices.
 */
export interface ProjectDraft {
  open: boolean;
  text: string;
  rows: DraftRow[] | null;
  etag: string | null;
  warnings: OutlineDraftWarning[];
  choices: DraftChoices;
  /** Null until the user picks: merge whenever a removed node holds text. */
  merge: boolean | null;
  pending: boolean;
  error: string | null;
}

export const EMPTY_DRAFT: ProjectDraft = {
  open: false,
  text: '',
  rows: null,
  etag: null,
  warnings: [],
  choices: {},
  merge: null,
  pending: false,
  error: null,
};

interface OutlineDraftState {
  drafts: Record<string, ProjectDraft>;
  patch: (projectId: string, patch: Partial<ProjectDraft>) => void;
  reset: (projectId: string) => void;
}

export const useOutlineDraftStore = create<OutlineDraftState>()((set) => ({
  drafts: {},
  patch: (projectId, patch) =>
    set((state) => ({
      drafts: { ...state.drafts, [projectId]: { ...(state.drafts[projectId] ?? EMPTY_DRAFT), ...patch } },
    })),
  reset: (projectId) =>
    set((state) => ({ drafts: { ...state.drafts, [projectId]: EMPTY_DRAFT } })),
}));

export function useProjectDraft(projectId: string): ProjectDraft {
  return useOutlineDraftStore((state) => state.drafts[projectId] ?? EMPTY_DRAFT);
}
