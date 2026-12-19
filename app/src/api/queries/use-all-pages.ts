import { useMemo } from 'react';
import {
  useQueries,
  useQuery,
  type UseQueryOptions,
  type UseQueryResult,
} from '@tanstack/react-query';

import type { Page } from '@/api/types';

export interface AllPages<T> {
  /** Stable while no page changes (so what is derived from it can be memoised). */
  items: T[];
  /** True until every page has been fetched. */
  loading: boolean;
  /** A page failed to load; `items` is then incomplete. */
  error: boolean;
  /** Re-fetches whichever pages failed. */
  retry: () => void;
}

/** The API's maximum page size, used for every page after the first. */
const MAX_PAGE = 200;

interface RestPages<T> {
  items: T[];
  pending: boolean;
  error: boolean;
  failed: UseQueryResult<Page<T>>[];
}

/** Module-level, so `useQueries` keeps its result while no page changes. */
function combinePages<T>(results: UseQueryResult<Page<T>>[]): RestPages<T> {
  return {
    items: results.flatMap((query) => query.data?.items ?? []),
    pending: results.some((query) => query.isPending),
    error: results.some((query) => query.isError),
    failed: results.filter((query) => query.isError),
  };
}

/**
 * Every item of a paged list: the first page (whose cache entry other screens share), then the
 * rest in pages of the API's maximum size, fetched together once the total is known.
 */
export function useAllPages<T, K extends readonly unknown[]>(
  first: UseQueryOptions<Page<T>, Error, Page<T>, K>,
  page: (params: { limit: number; offset: number }) => UseQueryOptions<Page<T>, Error, Page<T>, K>,
  enabled = true,
): AllPages<T> {
  const head = useQuery({ ...first, enabled });
  const total = head.data?.total ?? 0;
  const firstCount = head.data?.items.length ?? 0;
  const offsets: number[] = [];
  for (let offset = firstCount; firstCount > 0 && offset < total; offset += MAX_PAGE) {
    offsets.push(offset);
  }
  const rest = useQueries({
    queries: offsets.map((offset) => ({ ...page({ limit: MAX_PAGE, offset }), enabled })),
    combine: combinePages<T>,
  });
  const headItems = head.data?.items;
  const items = useMemo(() => [...(headItems ?? []), ...rest.items], [headItems, rest.items]);
  const error = head.isError || rest.error;
  return {
    items,
    loading: enabled && !error && (head.isPending || rest.pending),
    error,
    retry: () => {
      if (head.isError) void head.refetch();
      for (const query of rest.failed) void query.refetch();
    },
  };
}
