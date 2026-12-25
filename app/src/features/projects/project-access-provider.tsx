import { useMemo, type ReactNode } from 'react';

import type { Project } from '@/api/types';
import { ProjectAccessContext } from '@/features/projects/access';

/** What the signed-in user may do in this project (issue #341), for every control below it. */
export function ProjectAccessProvider({
  project,
  children,
}: {
  project: Pick<Project, 'myRole' | 'can'>;
  children: ReactNode;
}) {
  const value = useMemo(
    () => ({ role: project.myRole, can: project.can }),
    [project.myRole, project.can],
  );
  return <ProjectAccessContext.Provider value={value}>{children}</ProjectAccessContext.Provider>;
}
