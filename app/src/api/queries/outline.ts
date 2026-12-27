import { queryOptions, useMutation, useQueryClient, type QueryClient } from '@tanstack/react-query';

import { apiClient, unwrap } from '@/api/client';
import type {
  OutlineNode,
  OutlineNodeCreate,
  OutlineNodeHead,
  OutlineNodeTree,
  OutlineNodeUpdate,
  Page,
  SectionCompare,
  SectionVersion,
  SectionVersionDetail,
} from '@/api/types';
import { sha256Hex } from '@/lib/content-hash';
import { assignPositions, descendantIds, nextOrderIndex } from '@/features/outline/model';
import { isOutlineBusy } from '@/features/outline/outline-activity';
import { mergeSourceScope } from '@/features/outline/source-scope';

import { COLLABORATION_POLL_MS } from './comments';
import { digestKeys } from './digests';
import { projectKeys } from './keys';

export type OutlineFlatSnapshot = [readonly unknown[], Page<OutlineNode> | undefined][];

/** Snapshots every cached `outline.flat` page for `projectId` (any `{limit,offset}` params) for rollback. */
export function snapshotFlat(queryClient: QueryClient, projectId: string): OutlineFlatSnapshot {
  return queryClient.getQueriesData<Page<OutlineNode>>({
    queryKey: projectKeys.outlineList(projectId, 'flat'),
  });
}

export function restoreFlat(queryClient: QueryClient, snapshot: OutlineFlatSnapshot): void {
  for (const [key, data] of snapshot) {
    queryClient.setQueryData(key, data);
  }
}

/** Applies `updateItems` to every cached `outline.flat` page for `projectId`, re-deriving positions. */
export function patchFlat(
  queryClient: QueryClient,
  projectId: string,
  updateItems: (items: OutlineNode[]) => OutlineNode[],
): void {
  queryClient.setQueriesData<Page<OutlineNode>>(
    { queryKey: projectKeys.outlineList(projectId, 'flat') },
    (page) => {
      if (!page) return page;
      const items = assignPositions(updateItems(page.items));
      return { ...page, items, total: items.length };
    },
  );
}

function wordCount(markdown: string): number {
  return markdown.trim().length === 0 ? 0 : markdown.trim().split(/\s+/).length;
}

/**
 * Mirrors `OutlineService._normalize_content_lock` (issue #113) for the optimistic row: an
 * explicit `contentLocked` wins over the current value, and a write that blanks a locked node's
 * content clears the lock in the same write.
 */
function contentLockedAfter(
  current: OutlineNode,
  body: OutlineNodeUpdate,
  contentMarkdown: string,
): boolean {
  const next = body.contentLocked ?? current.contentLocked;
  return next && contentMarkdown.trim().length > 0;
}

/** More changed rows than this and a refresh takes the whole outline again (`ids` takes at most 200). */
const MAX_CHANGED_ROWS = 50;

async function fetchFlat(
  projectId: string,
  query: { limit?: number; offset?: number; fields?: 'head'; ids?: string[] },
): Promise<Page<OutlineNode>> {
  const page = await unwrap(
    apiClient.GET('/api/v1/projects/{project_id}/outline', {
      params: { path: { project_id: projectId }, query: { ...query, format: 'flat' } },
    }),
  );
  // The spec types this endpoint's response as a union (`format` and `fields` are runtime query
  // params TS can't narrow by); we asked for flat rows.
  return page as Page<OutlineNode>;
}

/**
 * The head list's `ETag` each cached outline object was refreshed against. Keyed by the object, so
 * an outline changed here since (a patch, a restore, a badge bump: each a new object) or a refresh
 * whose result was thrown away never answers for the server's state: its next refresh is a 200.
 */
const headEtags = new WeakMap<Page<OutlineNode>, string>();

/** The cached row unchanged when the head row says nothing new, so it keeps its identity. */
function sameHead(kept: OutlineNode, row: OutlineNodeHead): boolean {
  return (Object.keys(row) as (keyof OutlineNodeHead)[]).every(
    (field) => JSON.stringify(kept[field]) === JSON.stringify(row[field]),
  );
}

/**
 * Issue #445: refreshes an outline the cache holds whole from its head list - the rows without
 * their texts, citations and review, a tenth of the book's size, and an empty `304` while nothing
 * changed since the last refresh (the client sends `If-None-Match` itself: API requests never use
 * the browser's cache, `client.ts`). A row whose `rev` still equals the cached one keeps its heavy
 * fields; the others (changed, new, or patched here since: `rev` null) are fetched by id. Rows the
 * head list no longer has are gone.
 */
async function refreshFlat(
  projectId: string,
  params: { limit?: number },
  previous: Page<OutlineNode>,
): Promise<Page<OutlineNode>> {
  const etag = headEtags.get(previous);
  const result = await apiClient.GET('/api/v1/projects/{project_id}/outline', {
    params: {
      path: { project_id: projectId },
      query: { ...params, format: 'flat', fields: 'head' },
    },
    ...(etag ? { headers: { 'If-None-Match': etag } } : {}),
  });
  if (result.response.status === 304) return previous;
  const head = (await unwrap(Promise.resolve(result))) as unknown as Page<OutlineNodeHead>;
  const nextEtag = result.response.headers.get('ETag');
  const cached = new Map(previous.items.map((node) => [node.id, node]));
  const changed = head.items
    .filter((row) => !cached.get(row.id)?.rev || cached.get(row.id)?.rev !== row.rev)
    .map((row) => row.id);
  if (changed.length > MAX_CHANGED_ROWS) return fetchFlat(projectId, params);
  const fresh = new Map<string, OutlineNode>();
  if (changed.length > 0) {
    for (const node of (await fetchFlat(projectId, { ids: changed, limit: 5000 })).items) {
      fresh.set(node.id, node);
    }
  }
  const items: OutlineNode[] = [];
  for (const row of head.items) {
    const full = fresh.get(row.id);
    const kept = cached.get(row.id);
    // A changed row deleted between the two requests is simply not there any more.
    if (full) items.push(full);
    else if (kept && kept.rev === row.rev)
      items.push(sameHead(kept, row) ? kept : { ...kept, ...row });
  }
  const unchanged =
    items.length === previous.items.length &&
    head.total === previous.total &&
    items.every((node, index) => node === previous.items[index]);
  const page = unchanged ? previous : { ...head, items };
  if (nextEtag) headEtags.set(page, nextEtag);
  return page;
}

export const outline = {
  /** `format=flat` — the canonical shape, one row per node addressed by `parentId`/`orderIndex`. */
  flat: (projectId: string, params: { limit?: number; offset?: number } = {}) =>
    queryOptions({
      queryKey: [...projectKeys.outlineList(projectId, 'flat'), params],
      // The row badges (open comments, pending suggestions) change when other people act.
      // Not while this tab is editing the outline (`outline-activity.ts`). Paused in a hidden tab
      // (`refetchIntervalInBackground` is off).
      refetchInterval: () => (isOutlineBusy(projectId) ? false : COLLABORATION_POLL_MS),
      // The refresh keeps unchanged rows (and an unchanged outline) as the very objects they were,
      // and the ETag map is keyed by the cached object: structural sharing would swap it.
      structuralSharing: false,
      queryFn: async ({ client, queryKey }) => {
        const previous = client.getQueryData<Page<OutlineNode>>(queryKey);
        if (previous !== undefined && !params.offset && previous.items.length === previous.total) {
          return refreshFlat(projectId, params, previous);
        }
        return fetchFlat(projectId, params);
      },
    }),

  /** `format=tree` — root-level nodes nested with `children`, a rendering convenience over the same rows. */
  tree: (projectId: string, params: { limit?: number; offset?: number } = {}) =>
    queryOptions({
      queryKey: [...projectKeys.outlineList(projectId, 'tree'), params],
      queryFn: async () => {
        const page = await unwrap(
          apiClient.GET('/api/v1/projects/{project_id}/outline', {
            params: { path: { project_id: projectId }, query: { ...params, format: 'tree' } },
          }),
        );
        return page as Page<OutlineNodeTree>;
      },
    }),

  node: (projectId: string, nodeId: string) =>
    queryOptions({
      queryKey: projectKeys.outlineNode(projectId, nodeId),
      queryFn: () =>
        unwrap(
          apiClient.GET('/api/v1/projects/{project_id}/outline/{node_id}', {
            params: { path: { project_id: projectId, node_id: nodeId } },
          }),
        ),
    }),

  /** The section's history, newest first (issue #364); refetched with the section. */
  versions: (projectId: string, nodeId: string) =>
    queryOptions<SectionVersion[]>({
      queryKey: [...projectKeys.outlineNode(projectId, nodeId), 'versions'] as const,
      queryFn: async () =>
        (
          await unwrap(
            apiClient.GET('/api/v1/projects/{project_id}/outline/{node_id}/versions', {
              params: { path: { project_id: projectId, node_id: nodeId } },
            }),
          )
        ).items,
    }),

  /** One history entry with its text; an entry's text never changes once it is not current. */
  version: (projectId: string, nodeId: string, versionId: string) =>
    queryOptions<SectionVersionDetail>({
      queryKey: ['section-version', projectId, nodeId, versionId] as const,
      queryFn: () =>
        unwrap(
          apiClient.GET('/api/v1/projects/{project_id}/outline/{node_id}/versions/{version_id}', {
            params: { path: { project_id: projectId, node_id: nodeId, version_id: versionId } },
          }),
        ),
    }),

  /**
   * What saving `text` over the section's stored text would change (issue #364). Fetched once per
   * opening of the comparison (`gcTime: 0`): the stored text moves on, an old answer is never reused.
   * Keyed outside the project's keys, so invalidating the section never swaps the comparison shown.
   */
  compare: (projectId: string, nodeId: string, text: string, base = '') =>
    queryOptions<SectionCompare>({
      // `base` names the stored text the caller expects to compare against (its hash), so a
      // comparison made before the section changed is not served for it afterwards.
      queryKey: ['section-compare', projectId, nodeId, base, text] as const,
      queryFn: () =>
        unwrap(
          apiClient.POST('/api/v1/projects/{project_id}/outline/{node_id}/compare', {
            params: { path: { project_id: projectId, node_id: nodeId } },
            body: { text },
          }),
        ),
      staleTime: Infinity,
      gcTime: 0,
      retry: false,
    }),
};

/**
 * Optimistically inserts a placeholder row (temp id `optimistic-<uuid>`) at
 * `nextOrderIndex`, so the tree updates before the server responds; rolls
 * back on error. On success, invalidates so the placeholder is replaced by
 * the server's real row (real id, `wordBudget`, etc).
 */
export function useCreateOutlineNodeMutation(projectId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (body: OutlineNodeCreate) =>
      unwrap(
        apiClient.POST('/api/v1/projects/{project_id}/outline', {
          params: { path: { project_id: projectId } },
          body,
        }),
      ),
    onMutate: async (body) => {
      await queryClient.cancelQueries({ queryKey: projectKeys.outlineList(projectId, 'flat') });
      const previous = snapshotFlat(queryClient, projectId);
      patchFlat(queryClient, projectId, (items) => {
        const targetPages = body.targetPages ?? 1;
        const optimistic: OutlineNode = {
          id: `optimistic-${crypto.randomUUID()}`,
          parentId: body.parentId ?? null,
          orderIndex: body.orderIndex ?? nextOrderIndex(body.parentId ?? null, items),
          cliKey: null,
          title: body.title,
          summary: body.summary ?? '',
          level: 0,
          sectionNumber: '',
          status: 'not_started',
          targetPages,
          wordBudget: Math.round(targetPages * 350),
          actualWords: 0,
          equationDensityLevel: body.equationDensityLevel ?? 3,
          mathLevel: body.mathLevel ?? 'rigorous',
          subPrompt: body.subPrompt ?? null,
          contentMarkdown: '',
          contentLatex: '',
          ragCitations: [],
          reviewerScore: null,
          reviewerNotes: null,
          contentLocked: false,
          sourceScope: 'inherit',
          sourceIds: [],
          createdAt: new Date().toISOString(),
          updatedAt: new Date().toISOString(),
        };
        return [...items, optimistic];
      });
      return { previous };
    },
    onError: (_error, _body, context) => {
      if (context) restoreFlat(queryClient, context.previous);
    },
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: projectKeys.outline(projectId) });
    },
  });
}

/**
 * Optimistically merges the patch into the node's row (and, when
 * `parentId`/`orderIndex` change, re-derives sibling order the way
 * `OutlineService.update` does — new-parent siblings renumbered
 * contiguously with the moved node inserted at its requested position);
 * rolls back on error. On success: updates the node's own cache entry and
 * invalidates the flat/tree list views.
 */
/**
 * Fields the server recomputes from a PATCH (`OutlineService.update`), per field of the request:
 * a node's cache entry takes these from the response alongside the fields the PATCH sent.
 */
const SERVER_DERIVED_FIELDS: Partial<Record<keyof OutlineNodeUpdate, (keyof OutlineNode)[]>> = {
  contentMarkdown: ['contentLocked', 'actualWords', 'status', 'contentHash'],
  contentLatex: ['contentLocked', 'actualWords', 'status'],
  targetPages: ['wordBudget'],
  parentId: ['parentId', 'orderIndex', 'sectionNumber', 'level'],
  orderIndex: ['parentId', 'orderIndex', 'sectionNumber', 'level'],
  sourceScope: ['sourceScope', 'sourceIds'],
  sourceIds: ['sourceScope', 'sourceIds'],
};

/**
 * The `contentHash` of the section text this client last saw the server hold (the single-node
 * cache entry, which every content PATCH and accepted suggestion keeps current): what an autosave or
 * an accept sends as `expectedContentHash`. Falls back to hashing the cached server text (exactly as
 * the server stored it, line endings included) where a response carried no hash; `undefined` when
 * the section is not cached or hashing is unavailable.
 */
export async function baseContentHash(
  queryClient: QueryClient,
  projectId: string,
  nodeId: string,
): Promise<string | undefined> {
  const node = queryClient.getQueryData<OutlineNode>(projectKeys.outlineNode(projectId, nodeId));
  if (!node) return undefined;
  if (node.contentHash) return node.contentHash;
  return (await sha256Hex(node.contentMarkdown)) ?? undefined;
}

export function useUpdateOutlineNodeMutation(
  projectId: string,
  nodeId: string,
  { handlesErrors = false }: { handlesErrors?: boolean } = {},
) {
  const queryClient = useQueryClient();
  return useMutation({
    // The editor's autosave shows its own failures (the save badge, a message under the toolbar, the
    // "changed elsewhere" notice for a conflict); a raw toast on top would contradict Keep mine.
    ...(handlesErrors ? { meta: { handlesErrors: true } } : {}),
    mutationFn: (body: OutlineNodeUpdate) =>
      unwrap(
        apiClient.PATCH('/api/v1/projects/{project_id}/outline/{node_id}', {
          params: { path: { project_id: projectId, node_id: nodeId } },
          body,
        }),
      ),
    onMutate: async (body) => {
      await queryClient.cancelQueries({ queryKey: projectKeys.outlineList(projectId, 'flat') });
      // A section fetch that started before this save must not land after it and put the old text
      // (and its hash) back over what the save returns.
      if (body.contentMarkdown !== undefined) {
        await queryClient.cancelQueries({ queryKey: projectKeys.outlineNode(projectId, nodeId) });
      }
      const previous = snapshotFlat(queryClient, projectId);
      patchFlat(queryClient, projectId, (items) => {
        const current = items.find((item) => item.id === nodeId);
        if (!current) return items;

        const contentMarkdown = body.contentMarkdown ?? current.contentMarkdown;
        // Request-only fields (a guard, the editor instance), not node fields.
        const { expectedContentHash: _guard, editSession: _session, ...fields } = body;
        void _guard;
        void _session;
        const merged: OutlineNode = {
          ...current,
          ...fields,
          // The list rows carry no hash; the one the server returns arrives with the response.
          ...(body.contentMarkdown !== undefined ? { contentHash: null } : {}),
          // Its heavy fields are this client's now: the next refresh takes the row again (#445).
          ...(body.contentMarkdown !== undefined ||
          body.contentLatex !== undefined ||
          body.subPrompt !== undefined ||
          body.reviewerNotes !== undefined
            ? { rev: null }
            : {}),
          parentId: body.parentId ?? current.parentId,
          orderIndex: body.orderIndex ?? current.orderIndex,
          title: body.title ?? current.title,
          summary: body.summary ?? current.summary,
          status: body.status ?? current.status,
          targetPages: body.targetPages ?? current.targetPages,
          wordBudget: body.wordBudget ?? current.wordBudget,
          equationDensityLevel: body.equationDensityLevel ?? current.equationDensityLevel,
          mathLevel: body.mathLevel ?? current.mathLevel,
          contentMarkdown,
          contentLatex: body.contentLatex ?? current.contentLatex,
          contentLocked: contentLockedAfter(current, body, contentMarkdown),
          ...mergeSourceScope(current, body),
          actualWords:
            body.contentMarkdown !== undefined ? wordCount(contentMarkdown) : current.actualWords,
          updatedAt: new Date().toISOString(),
        };

        const rest = items.filter((item) => item.id !== nodeId);
        const moving = body.parentId !== undefined || body.orderIndex !== undefined;
        if (!moving) {
          return items.map((item) => (item.id === nodeId ? merged : item));
        }

        const newSiblings = rest
          .filter((item) => item.parentId === merged.parentId)
          .sort((a, b) => a.orderIndex - b.orderIndex);
        const insertAt =
          body.orderIndex !== undefined
            ? Math.max(0, Math.min(body.orderIndex ?? merged.orderIndex, newSiblings.length))
            : newSiblings.length;
        newSiblings.splice(insertAt, 0, merged);
        const renumbered = new Map(newSiblings.map((item, index) => [item.id, index]));

        return items.map((item) => {
          if (item.id === nodeId) return { ...merged, orderIndex: renumbered.get(nodeId) ?? 0 };
          const newIndex = renumbered.get(item.id);
          return newIndex !== undefined ? { ...item, orderIndex: newIndex } : item;
        });
      });
      return { previous };
    },
    onError: (_error, _body, context) => {
      if (context) restoreFlat(queryClient, context.previous);
    },
    onSuccess: async (node, body) => {
      // A section fetch that started while this save was in flight answers with the text from before
      // it: cancelled here (the `onMutate` cancel only covers fetches that began earlier), so it can
      // neither land after the save nor be adopted by the editor as "the server's version".
      if (body.contentMarkdown !== undefined) {
        await queryClient.cancelQueries({ queryKey: projectKeys.outlineNode(projectId, nodeId) });
        // A chapter digest says when its chapter's text changed since it was drafted (issue #449).
        void queryClient.invalidateQueries({
          queryKey: digestKeys.list(projectId),
        });
      }
      // Merge only what this PATCH sent (plus what the server derives from it) over the cached
      // node: two PATCHes can be in flight at once (an autosave and a lock toggle), and a late
      // response carrying the other one's older fields must not overwrite them.
      const touched = new Set<keyof OutlineNode>(
        (Object.keys(body) as (keyof OutlineNodeUpdate)[]).filter(
          (key) => key !== 'expectedContentHash' && key !== 'editSession',
        ) as (keyof OutlineNode)[],
      );
      for (const key of Object.keys(body) as (keyof OutlineNodeUpdate)[]) {
        for (const derived of SERVER_DERIVED_FIELDS[key] ?? []) touched.add(derived);
      }
      queryClient.setQueryData<OutlineNode>(projectKeys.outlineNode(projectId, nodeId), (old) => {
        if (!old) return node;
        const merged: Record<string, unknown> = { ...old, updatedAt: node.updatedAt };
        for (const key of touched) merged[key] = node[key];
        return merged as unknown as OutlineNode;
      });
      void queryClient.invalidateQueries({ queryKey: projectKeys.outlineList(projectId, 'flat') });
      void queryClient.invalidateQueries({ queryKey: projectKeys.outlineList(projectId, 'tree') });
      // The server re-anchors the section's comments on every content save (issue #182): pick up
      // their new positions, and the open/orphaned status that goes with them.
      if (body.contentMarkdown !== undefined) {
        void queryClient.invalidateQueries({
          queryKey: projectKeys.nodeComments(projectId, nodeId),
        });
        // The overview's citation counts read the text (issue #386, A3b).
        void queryClient.invalidateQueries({
          queryKey: projectKeys.review(projectId),
          exact: true,
        });
      }
    },
  });
}

/**
 * PATCHes several nodes at once (e.g. `SourcesDialog`'s "Assign to chapters…", issue #138),
 * each independently — resolves with how many succeeded/failed rather than rejecting on the
 * first failure. Invalidates every outline view once they have all settled.
 */
export function useUpdateOutlineNodesMutation(projectId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (updates: { nodeId: string; body: OutlineNodeUpdate }[]) => {
      const results = await Promise.allSettled(
        updates.map(({ nodeId, body }) =>
          unwrap(
            apiClient.PATCH('/api/v1/projects/{project_id}/outline/{node_id}', {
              params: { path: { project_id: projectId, node_id: nodeId } },
              body,
            }),
          ),
        ),
      );
      const failed = results.filter((result) => result.status === 'rejected').length;
      return { succeeded: results.length - failed, failed };
    },
    onSettled: () => {
      void queryClient.invalidateQueries({ queryKey: projectKeys.outline(projectId) });
    },
  });
}

/**
 * `POST .../outline/unlock-all` (issue #113): clears `contentLocked` on every node of the
 * project in one request, so the next full run regenerates everything. Optimistically clears
 * the flag on every cached row; rolls back on error; on success replaces every cached flat page
 * with the outline the server returned (the endpoint answers with the whole outline, so no
 * refetch is needed) and invalidates the tree view.
 */
export function useUnlockAllOutlineMutation(projectId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: () =>
      unwrap(
        apiClient.POST('/api/v1/projects/{project_id}/outline/unlock-all', {
          params: { path: { project_id: projectId } },
        }),
      ),
    onMutate: async () => {
      await queryClient.cancelQueries({ queryKey: projectKeys.outlineList(projectId, 'flat') });
      const previous = snapshotFlat(queryClient, projectId);
      patchFlat(queryClient, projectId, (items) =>
        items.map((item) => (item.contentLocked ? { ...item, contentLocked: false } : item)),
      );
      return { previous };
    },
    onError: (_error, _variables, context) => {
      if (context) restoreFlat(queryClient, context.previous);
    },
    onSuccess: (page) => {
      patchFlat(queryClient, projectId, () => page.items);
      void queryClient.invalidateQueries({ queryKey: projectKeys.outlineList(projectId, 'tree') });
    },
  });
}

/**
 * Optimistically removes the node and every descendant from `outline.flat`;
 * rolls back on error. On success: invalidates every outline view for the
 * project (the deleted subtree is gone server-side too).
 */
export function useDeleteOutlineNodeMutation(projectId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (nodeId: string) =>
      unwrap(
        apiClient.DELETE('/api/v1/projects/{project_id}/outline/{node_id}', {
          params: { path: { project_id: projectId, node_id: nodeId } },
        }),
      ),
    onMutate: async (nodeId) => {
      await queryClient.cancelQueries({ queryKey: projectKeys.outlineList(projectId, 'flat') });
      const previous = snapshotFlat(queryClient, projectId);
      patchFlat(queryClient, projectId, (items) => {
        const removed = descendantIds(nodeId, items);
        removed.add(nodeId);
        return items.filter((item) => !removed.has(item.id));
      });
      return { previous };
    },
    onError: (_error, _nodeId, context) => {
      if (context) restoreFlat(queryClient, context.previous);
    },
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: projectKeys.outline(projectId) });
    },
  });
}

/**
 * `POST .../versions/{versionId}/restore` (issue #364): the section's text becomes that entry's
 * again, as a save guarded by `expectedContentHash`. The returned node replaces the section's cache
 * entries; the history is refetched.
 */
export function useRestoreVersionMutation(projectId: string, nodeId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    meta: { handlesErrors: true },
    mutationFn: ({
      versionId,
      expectedContentHash,
    }: {
      versionId: string;
      expectedContentHash: string;
    }) =>
      unwrap(
        apiClient.POST(
          '/api/v1/projects/{project_id}/outline/{node_id}/versions/{version_id}/restore',
          {
            params: { path: { project_id: projectId, node_id: nodeId, version_id: versionId } },
            body: { expectedContentHash },
          },
        ),
      ),
    onMutate: () =>
      queryClient.cancelQueries({ queryKey: projectKeys.outlineNode(projectId, nodeId) }),
    onSuccess: async (node) => {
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
      void queryClient.invalidateQueries({
        queryKey: [...projectKeys.outlineNode(projectId, nodeId), 'versions'],
      });
      void queryClient.invalidateQueries({ queryKey: projectKeys.nodeComments(projectId, nodeId) });
    },
    onError: () => {
      void queryClient.invalidateQueries({ queryKey: projectKeys.outlineNode(projectId, nodeId) });
      void queryClient.invalidateQueries({ queryKey: projectKeys.review(projectId), exact: true });
    },
  });
}
