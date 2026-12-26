import { useMutation, useQueryClient, type QueryClient } from '@tanstack/react-query';

import { apiClient, unwrap } from '@/api/client';
import type {
  Comment,
  OutlineNode,
  Page,
  RevisionCreate,
  SuggestionAccepted,
  StartedRevision,
} from '@/api/types';

import { bumpNodeCount, invalidateAfterWrite, patchComments } from './comments';
import { projectKeys } from './keys';

/** The copilot (issue #182 phase 4): revisions, suggestions and what accepting one does to the caches. */

/** Puts `row` into a node's threads: a new thread at the end, a row of an existing thread after its last row. */
function insertRow(items: Comment[], row: Comment): Comment[] {
  if (items.some((item) => item.id === row.id)) return replaceRow(items, row);
  if (row.threadId === row.id) return [...items, row];
  let last = -1;
  items.forEach((item, i) => {
    if (item.threadId === row.threadId) last = i;
  });
  const next = [...items];
  next.splice(last === -1 ? next.length : last + 1, 0, row);
  return next;
}

/** `row` instead of the row with its id, keeping the thread's anchor and status on its replies. */
function replaceRow(items: Comment[], row: Comment): Comment[] {
  return items.map((item) => (item.id === row.id ? row : item));
}

/** Writes a suggestion the server sent (a progress terminal event, a poll, a mutation response) into the node's threads. */
export function putSuggestion(
  queryClient: QueryClient,
  projectId: string,
  nodeId: string,
  suggestion: Comment,
): void {
  patchComments(queryClient, projectId, nodeId, (items) => insertRow(items, suggestion));
}

function isActive(status: Comment['status'] | undefined): boolean {
  return status === 'running' || status === 'pending';
}

/** The row badge follows the suggestion leaving the running/pending states. */
export function settleSuggestion(
  queryClient: QueryClient,
  projectId: string,
  nodeId: string,
  before: Comment['status'] | undefined,
  after: Comment['status'],
): void {
  if (isActive(before) && !isActive(after)) {
    bumpNodeCount(queryClient, projectId, nodeId, 'pendingSuggestionCount', -1);
  }
  void queryClient.invalidateQueries({ queryKey: projectKeys.outlineList(projectId, 'flat') });
  void queryClient.invalidateQueries({ queryKey: projectKeys.outlineList(projectId, 'tree') });
  void queryClient.invalidateQueries({ queryKey: projectKeys.nodeComments(projectId, nodeId) });
  // An accepted fix resolves the review issues it fixed: the book-wide overview moves too.
  void queryClient.invalidateQueries({ queryKey: projectKeys.review(projectId) });
}

export function currentStatus(
  queryClient: QueryClient,
  projectId: string,
  nodeId: string,
  suggestionId: string,
): Comment['status'] | undefined {
  return queryClient
    .getQueryData<Page<Comment>>(projectKeys.nodeComments(projectId, nodeId))
    ?.items.find((item) => item.id === suggestionId)?.status;
}

/** The mutation key of a project's proofread requests (`useIsMutating` shows it is busy). */
export const proofreadKey = (projectId: string) => ['proofread', projectId] as const;

/**
 * `POST .../outline/{nodeId}/proofread`: one `running` proofread suggestion per section with text under
 * the node (the node itself when it is a section). Each goes into its section's threads at once, so its
 * card appears and the section's badge counts it.
 */
export function useProofreadMutation(projectId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationKey: proofreadKey(projectId),
    meta: { handlesErrors: true },
    mutationFn: async (nodeId: string): Promise<Comment[]> =>
      (
        await unwrap(
          apiClient.POST('/api/v1/projects/{project_id}/outline/{node_id}/proofread', {
            params: { path: { project_id: projectId, node_id: nodeId } },
          }),
        )
      ).suggestions,
    onSuccess: (suggestions) => {
      for (const suggestion of suggestions) {
        putSuggestion(queryClient, projectId, suggestion.nodeId, suggestion);
        bumpNodeCount(queryClient, projectId, suggestion.nodeId, 'pendingSuggestionCount', 1);
      }
    },
    onSettled: (_data, _error, nodeId) => invalidateAfterWrite(queryClient, projectId, nodeId),
  });
}

/**
 * `POST .../revisions`. A revise answers with its new `running` suggestion, which goes into the
 * node's threads at once (its card appears and the row badge counts it); a rewrite answers with the
 * regenerate run it became, so the node's status and the run list are refetched instead.
 */
export function useStartRevisionMutation(projectId: string, nodeId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    meta: { handlesErrors: true },
    mutationFn: (body: RevisionCreate): Promise<StartedRevision> =>
      unwrap(
        apiClient.POST('/api/v1/projects/{project_id}/outline/{node_id}/revisions', {
          params: { path: { project_id: projectId, node_id: nodeId } },
          body,
        }),
      ),
    onSuccess: (started) => {
      if (started.kind === 'suggestion') {
        putSuggestion(queryClient, projectId, nodeId, started.suggestion);
        bumpNodeCount(queryClient, projectId, nodeId, 'pendingSuggestionCount', 1);
      } else {
        void queryClient.invalidateQueries({ queryKey: projectKeys.runs(projectId) });
        void queryClient.invalidateQueries({ queryKey: projectKeys.outline(projectId) });
      }
    },
    onSettled: () => invalidateAfterWrite(queryClient, projectId, nodeId),
  });
}

export interface AcceptVariables {
  suggestionId: string;
  /** Apply just these hunks (section scope); a partial accept settles no thread or issue. */
  hunkIndexes?: number[];
  /** The `contentHash` of the section text the client shows, after flushing autosave. */
  expectedContentHash?: string | undefined;
  /** The suggestion changes nothing: the section the answer carries is not adopted (it may be
   * older than a save in flight, which the accept did not wait for). */
  unchanged?: boolean;
}

/**
 * `POST /suggestions/{id}/accept`. On success the returned node (its text, its new `contentHash`)
 * replaces the section's cache entry and the list rows, the suggestion row becomes `accepted`, and
 * the node's threads are refetched (other cards were re-anchored, the addressed ones resolved).
 * On any failure the section is fetched again so the editor shows what the server holds.
 */
export function useAcceptSuggestionMutation(projectId: string, nodeId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    meta: { handlesErrors: true },
    mutationFn: ({
      suggestionId,
      hunkIndexes,
      expectedContentHash,
    }: AcceptVariables): Promise<SuggestionAccepted> =>
      unwrap(
        apiClient.POST('/api/v1/suggestions/{suggestion_id}/accept', {
          params: { path: { suggestion_id: suggestionId } },
          body: {
            ...(hunkIndexes ? { hunkIndexes } : {}),
            ...(expectedContentHash ? { expectedContentHash } : {}),
          },
        }),
      ),
    // A section fetch that started before the accept must not land after it and put the old text
    // (and its hash) back over what the accept returns.
    onMutate: () =>
      queryClient.cancelQueries({ queryKey: projectKeys.outlineNode(projectId, nodeId) }),
    onSuccess: async ({ suggestion, node }, { suggestionId, unchanged }) => {
      const before = currentStatus(queryClient, projectId, nodeId, suggestionId);
      if (unchanged) {
        putSuggestion(queryClient, projectId, nodeId, suggestion);
        settleSuggestion(queryClient, projectId, nodeId, before, suggestion.status);
        return;
      }
      await queryClient.cancelQueries({ queryKey: projectKeys.outlineNode(projectId, nodeId) });
      queryClient.setQueryData<OutlineNode>(projectKeys.outlineNode(projectId, nodeId), node);
      const listRow = { ...node, contentHash: null };
      queryClient.setQueriesData<Page<OutlineNode>>(
        { queryKey: projectKeys.outlineList(projectId, 'flat') },
        (page) =>
          page
            ? { ...page, items: page.items.map((item) => (item.id === nodeId ? listRow : item)) }
            : page,
      );
      putSuggestion(queryClient, projectId, nodeId, suggestion);
      settleSuggestion(queryClient, projectId, nodeId, before, suggestion.status);
    },
    onError: () => {
      void queryClient.invalidateQueries({ queryKey: projectKeys.outlineNode(projectId, nodeId) });
      void queryClient.invalidateQueries({ queryKey: projectKeys.nodeComments(projectId, nodeId) });
    },
  });
}

/** `POST /suggestions/{id}/reject` and `.../cancel`: both answer with the updated suggestion. */
function useSuggestionTransition(projectId: string, nodeId: string, action: 'reject' | 'cancel') {
  const queryClient = useQueryClient();
  return useMutation({
    meta: { handlesErrors: true },
    mutationFn: (suggestionId: string): Promise<Comment> =>
      unwrap(
        action === 'reject'
          ? apiClient.POST('/api/v1/suggestions/{suggestion_id}/reject', {
              params: { path: { suggestion_id: suggestionId } },
            })
          : apiClient.POST('/api/v1/suggestions/{suggestion_id}/cancel', {
              params: { path: { suggestion_id: suggestionId } },
            }),
      ),
    onSuccess: (suggestion) => {
      const before = currentStatus(queryClient, projectId, nodeId, suggestion.id);
      putSuggestion(queryClient, projectId, nodeId, suggestion);
      settleSuggestion(queryClient, projectId, nodeId, before, suggestion.status);
    },
    onError: () => {
      // Someone else (or the job itself) got there first: show what the server says.
      void queryClient.invalidateQueries({ queryKey: projectKeys.nodeComments(projectId, nodeId) });
    },
  });
}

export function useRejectSuggestionMutation(projectId: string, nodeId: string) {
  return useSuggestionTransition(projectId, nodeId, 'reject');
}

export function useCancelSuggestionMutation(projectId: string, nodeId: string) {
  return useSuggestionTransition(projectId, nodeId, 'cancel');
}

/** `PATCH` back the text a suggestion replaced ("Undo" right after an accept), guarded by the hash the accept returned. */
export function useRestoreContentMutation(projectId: string, nodeId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    meta: { handlesErrors: true },
    mutationFn: ({
      contentMarkdown,
      expectedContentHash,
    }: {
      contentMarkdown: string;
      expectedContentHash: string;
    }): Promise<OutlineNode> =>
      unwrap(
        apiClient.PATCH('/api/v1/projects/{project_id}/outline/{node_id}', {
          params: { path: { project_id: projectId, node_id: nodeId } },
          body: { contentMarkdown, expectedContentHash },
        }),
      ),
    onMutate: () =>
      queryClient.cancelQueries({ queryKey: projectKeys.outlineNode(projectId, nodeId) }),
    onSuccess: async (node) => {
      await queryClient.cancelQueries({ queryKey: projectKeys.outlineNode(projectId, nodeId) });
      queryClient.setQueryData<OutlineNode>(projectKeys.outlineNode(projectId, nodeId), node);
      invalidateAfterWrite(queryClient, projectId, nodeId);
    },
  });
}
