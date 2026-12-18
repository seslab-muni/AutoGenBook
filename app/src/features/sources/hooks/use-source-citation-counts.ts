import { useMemo } from 'react';
import { useQuery } from '@tanstack/react-query';

import { outline } from '@/api/queries/outline';
import { countBySource } from '@/features/editor/lib/rag-citation';

/** Client-side, display-only: how many `ragCitations` across the outline point at each source,
 * keyed by `Source.kbSourceId`. */
export function useSourceCitationCounts(projectId: string): ReadonlyMap<string, number> {
  const { data } = useQuery(outline.flat(projectId));

  return useMemo(() => {
    const counts = new Map<string, number>();
    for (const node of data?.items ?? []) countBySource(node.ragCitations ?? [], counts);
    return counts;
  }, [data]);
}
