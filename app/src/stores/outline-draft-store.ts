import { create } from 'zustand';

import type { OutlineDraftWarning, RunStatus } from '@/api/types';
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
  /** Bumped by every new input and by a reset: a parse answers only if it is still current. */
  ticket: number;
  /** What the draft was parsed from: parsed again when Apply finds the outline changed. */
  input: { text: string } | { fileId: string } | null;
  /** The outline proposal (a `plan` run) this draft follows, while there is one. */
  proposal: { runId: string; status: RunStatus } | null;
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
  ticket: 0,
  input: null,
  proposal: null,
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
      drafts: {
        ...state.drafts,
        [projectId]: { ...(state.drafts[projectId] ?? EMPTY_DRAFT), ...patch },
      },
    })),
  reset: (projectId) =>
    set((state) => ({
      drafts: {
        ...state.drafts,
        [projectId]: { ...EMPTY_DRAFT, ticket: (state.drafts[projectId]?.ticket ?? 0) + 1 },
      },
    })),
}));

export function useProjectDraft(projectId: string): ProjectDraft {
  return useOutlineDraftStore((state) => state.drafts[projectId] ?? EMPTY_DRAFT);
}
