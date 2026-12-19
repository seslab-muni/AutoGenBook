import { sources as sourcesQueries } from '@/api/queries/sources';
import { useAllPages, type AllPages } from '@/api/queries/use-all-pages';
import type { Source } from '@/api/types';

/**
 * Every source of the project. Shares the source list's first-page cache entry with
 * `useNodeSourceScope` and `SourcesDialog`, and pages through the rest when the project has more
 * sources than the first page holds.
 */
export function useProjectSources(projectId: string): Omit<AllPages<Source>, 'items'> & {
  sources: Source[];
} {
  const { items, ...rest } = useAllPages(sourcesQueries.list(projectId), (params) =>
    sourcesQueries.list(projectId, params),
  );
  return { sources: items, ...rest };
}
