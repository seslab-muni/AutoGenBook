import { useEffect, useMemo, useRef } from 'react';
import { useQuery } from '@tanstack/react-query';

import { citations as citationQueries } from '@/api/queries/citations';
import { projects } from '@/api/queries/projects';
import type { ProjectCitations } from '@/api/types';
import { toRendering, type CitationRendering } from '@/features/editor/lib/citation-rendering';

/** How long after a section's text settles the rendering is asked for again. */
export const CITATIONS_REFETCH_MS = 1_200;

export interface CitationRenderingState {
  rendering: CitationRendering;
  payload: ProjectCitations | undefined;
}

/**
 * The project's citations in its style. The API renders what is saved, so the rendering is asked
 * for again (debounced) when the section's saved version changes or its text holds clusters the
 * rendering does not have yet; until then those chips read as their sources' names.
 */
export function useCitationRendering(
  projectId: string,
  signatures: readonly string[],
  savedVersion: string,
): CitationRenderingState {
  const { data: project } = useQuery(projects.detail(projectId));
  const style = project?.citationStyle ?? null;
  const query = useQuery({
    ...citationQueries.preview(projectId, style),
    enabled: project !== undefined,
  });
  const { data, refetch } = query;
  const rendering = useMemo(() => toRendering(data), [data]);

  const missing = data ? signatures.filter((signature) => !(signature in data.clusters)) : [];
  const trigger = `${savedVersion}\n${missing.join('\n')}`;
  const loaded = data !== undefined;
  const lastTrigger = useRef(trigger);
  useEffect(() => {
    if (!loaded || trigger === lastTrigger.current) return undefined;
    const timer = window.setTimeout(() => {
      lastTrigger.current = trigger;
      void refetch();
    }, CITATIONS_REFETCH_MS);
    return () => window.clearTimeout(timer);
  }, [loaded, trigger, refetch]);

  return { rendering, payload: data };
}
