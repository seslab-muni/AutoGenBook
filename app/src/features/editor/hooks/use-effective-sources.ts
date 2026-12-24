import { useMemo } from 'react';
import { useQueries, useQuery } from '@tanstack/react-query';

import { sources as sourcesQueries } from '@/api/queries/sources';
import type { OutlineNode, Source } from '@/api/types';
import type { SourceNames } from '@/features/editor/lib/citation-keys';
import { resolveSourceScope, type EffectiveSourceScope } from '@/features/outline/source-scope';

/** The API's maximum page size, used for every page after the shared first one. */
const MAX_PAGE = 200;

export interface EffectiveSources {
  scope: EffectiveSourceScope;
  /** Sources the section can retrieve from (in scope and not failed). */
  sources: Source[];
  /** In-scope sources whose indexing failed; they are never searched. */
  failedSources: Source[];
  /** True until the whole project source list has been fetched. */
  loading: boolean;
  /** The list (or one of its extra pages) failed to load; `sources` is then incomplete. */
  error: boolean;
  /** Re-fetches whichever pages failed. */
  retry: () => void;
  scopeFrom: OutlineNode | undefined;
  /** Every project source's name by `kbSourceId` (in scope or not), for labelling citations. */
  sourceNames: SourceNames;
}

const FIELD = '\u0000';
const ROW = '\u0001';

interface ProjectSources {
  /** Every project source, all pages fetched so far. */
  all: Source[];
  /** Every project source's name by `kbSourceId`, for labelling citations. */
  sourceNames: SourceNames;
  loading: boolean;
  error: boolean;
  retry: () => void;
}

/**
 * Every source of the project: the shared first page of the list (one cache entry with
 * `useNodeSourceScope` and `SourcesDialog`) and the rest page by page when the project has more.
 */
export function useProjectSources(projectId: string): ProjectSources {
  const first = useQuery(sourcesQueries.list(projectId));
  const total = first.data?.total ?? 0;
  const firstCount = first.data?.items.length ?? 0;
  const extraOffsets: number[] = [];
  for (let offset = firstCount; offset < total; offset += MAX_PAGE) extraOffsets.push(offset);
  const extra = useQueries({
    queries: extraOffsets.map((offset) =>
      sourcesQueries.list(projectId, { limit: MAX_PAGE, offset }),
    ),
  });
  const all = [...(first.data?.items ?? []), ...extra.flatMap((query) => query.data?.items ?? [])];
  const error = first.isError || extra.some((query) => query.isError);
  // A new map only when a source is added, removed or renamed (the chips re-label on a new map).
  const namesKey = all.map((source) => `${source.kbSourceId}${FIELD}${source.name}`).join(ROW);
  const sourceNames = useMemo<SourceNames>(
    () =>
      new Map(
        namesKey ? namesKey.split(ROW).map((row) => row.split(FIELD) as [string, string]) : [],
      ),
    [namesKey],
  );
  return {
    all,
    sourceNames,
    loading: !error && (first.isPending || extra.some((query) => query.isPending)),
    error,
    retry: () => {
      if (first.isError) void first.refetch();
      for (const query of extra) if (query.isError) void query.refetch();
    },
  };
}

/**
 * The project sources a section effectively retrieves from: its resolved scope (own selection,
 * the nearest scoped ancestor's, or every project source) and the matching `Source` rows.
 */
export function useEffectiveSources(
  projectId: string,
  nodeId: string,
  flat: readonly OutlineNode[],
): EffectiveSources {
  const { all, sourceNames, loading, error, retry } = useProjectSources(projectId);
  const scope = resolveSourceScope(nodeId, flat);
  const scopeFrom = scope.fromNodeId
    ? flat.find((item) => item.id === scope.fromNodeId)
    : undefined;
  const wanted = scope.kind === 'selected' ? new Set(scope.sourceIds) : null;
  const inScope = wanted ? all.filter((source) => wanted.has(source.id)) : all;

  return {
    scope,
    sources: inScope.filter((source) => source.status !== 'error'),
    failedSources: inScope.filter((source) => source.status === 'error'),
    loading,
    error,
    retry,
    scopeFrom,
    sourceNames,
  };
}
