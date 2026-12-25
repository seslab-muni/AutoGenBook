import { createContext, useContext } from 'react';
import { Eye, MessageSquare, Pencil, type LucideIcon } from 'lucide-react';

import type { Project } from '@/api/types';

/** The signed-in user's role in a project (issue #341). `null` only under the API's observe mode. */
export type ProjectRole = NonNullable<Project['myRole']>;
/** What that role allows, as the API computed it (`api/application/access.py`): never re-derived here. */
export type ProjectCan = Project['can'];

export interface ProjectAccess {
  role: Project['myRole'];
  can: ProjectCan;
}

const EVERYTHING: ProjectCan = {
  comment: true,
  resolveOwn: true,
  resolve: true,
  dismissReview: true,
  suggest: true,
  acceptSuggestions: true,
  edit: true,
  sources: true,
  run: true,
  cancelRuns: true,
  settings: true,
  duplicate: true,
  share: true,
  delete: true,
  transfer: true,
  usage: true,
};

/**
 * Outside a project (and in component tests that render a piece of the studio on its own) the
 * default is the owner's access; the studio route wraps everything in `ProjectAccessProvider`
 * (`./project-access-provider.tsx`) with the project's own `myRole`/`can`.
 */
export const ProjectAccessContext = createContext<ProjectAccess>({
  role: 'owner',
  can: EVERYTHING,
});

export function useProjectAccess(): ProjectAccess {
  return useContext(ProjectAccessContext);
}

/** Why a control the role does not allow is unavailable (palette `disabledReason`s). */
export function notAllowedReason(role: Project['myRole']): string {
  return role ? `Not allowed for a ${role} of this project.` : 'Not allowed in this project.';
}

/** The icon and name of a role other than owner (hub cards, the studio header, the share list). */
export const ROLE_ICONS: Record<
  Exclude<ProjectRole, 'owner'>,
  { icon: LucideIcon; label: string }
> = {
  editor: { icon: Pencil, label: 'Editor' },
  reviewer: { icon: MessageSquare, label: 'Reviewer' },
  reader: { icon: Eye, label: 'Reader' },
};
