import { queryOptions } from '@tanstack/react-query';

import { apiClient, unwrap } from '@/api/client';

import { projectKeys } from './keys';

/** Passages the server finds per query (one embedding request each). */
export const SEARCH_LIMIT = 20;

export const search = {
  /**
   * `POST /projects/{id}/search` (issue #292): passages of the book found by their words and by
   * meaning. `textVersion` names the book's text the answer's offsets belong to (see
   * `outlineTextVersion`): once the text changes, an answer is asked for again instead of being
   * applied to other text. Answers stay fresh for a minute, so walking back to an earlier query
   * asks nothing. A failure leaves the list to the exact hits: never the error page.
   */
  book: (projectId: string, query: string, textVersion: string) =>
    queryOptions({
      queryKey: [...projectKeys.search(projectId), textVersion, query],
      queryFn: ({ signal }) =>
        unwrap(
          apiClient.POST('/api/v1/projects/{project_id}/search', {
            params: { path: { project_id: projectId } },
            body: { query, limit: SEARCH_LIMIT },
            signal,
          }),
        ),
      staleTime: 60_000,
      retry: false,
      throwOnError: false,
      // The text changed under the same query (a run, a collaborator, an autosave): the previous
      // answer stays on screen until the new one comes (`passageHits` drops what no longer fits).
      placeholderData: (previous, previousQuery) =>
        previousQuery?.queryKey[2] === projectId && previousQuery.queryKey.at(-1) === query
          ? previous
          : undefined,
    }),
};

/** A name for the book's text as the outline loaded here has it: changes whenever a section does. */
export function outlineTextVersion(sections: readonly { id: string; updatedAt: string }[]): string {
  let newest = '';
  for (const section of sections) if (section.updatedAt > newest) newest = section.updatedAt;
  return `${sections.length}:${newest}`;
}
