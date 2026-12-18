import { useCallback, useMemo } from 'react';
import { useQueryClient, type QueryClient } from '@tanstack/react-query';
import { toast } from 'sonner';

import { ApiError, apiClient, unwrap } from '@/api/client';
import { outline, patchFlat } from '@/api/queries/outline';
import { projectKeys } from '@/api/queries/keys';
import type { OutlineNode, OutlineNodeUpdate, OutlineTreeReplace, Page } from '@/api/types';
import {
  applyInsert,
  applyPlacement,
  applyRemove,
  structureSnapshot,
  type Placement,
} from '@/features/outline/commands';
import { useOutlineHistory, type OutlineHistoryEntry } from '@/stores/outline-history-store';

const WORDS_PER_PAGE = 350;

/**
 * One serial queue per project: the tree editor's writes reach the server in the order they were
 * made (an insert, then an indent of the new row, ...), each applied to the cache optimistically
 * first. The outline is refetched once the queue drains, never between two queued writes (a
 * refetch from the middle of a burst would briefly undo the later optimistic edits).
 */
const queues = new Map<string, { tail: Promise<void>; pending: number }>();

function problemText(error: unknown, fallback: string): string {
  const problem = error instanceof ApiError ? error.problem : undefined;
  return problem?.detail ?? problem?.title ?? fallback;
}

function enqueue(
  queryClient: QueryClient,
  projectId: string,
  task: () => Promise<unknown>,
  failure: string,
  onFailure: () => void,
): Promise<void> {
  const queue = queues.get(projectId) ?? { tail: Promise.resolve(), pending: 0 };
  queues.set(projectId, queue);
  queue.pending += 1;
  void queryClient.cancelQueries({ queryKey: projectKeys.outlineList(projectId, 'flat') });
  queue.tail = queue.tail
    .then(task)
    .then(
      () => undefined,
      (error: unknown) => {
        onFailure();
        toast.error(problemText(error, failure));
      },
    )
    .finally(() => {
      queue.pending -= 1;
      if (queue.pending === 0) {
        void queryClient.invalidateQueries({ queryKey: projectKeys.outline(projectId) });
        void queryClient.invalidateQueries({ queryKey: projectKeys.detail(projectId) });
      }
    });
  return queue.tail;
}

function newNode(
  id: string,
  title: string,
  placement: Placement,
  equationDensityLevel: number,
): OutlineNode {
  const now = new Date().toISOString();
  return {
    id,
    ...placement,
    cliKey: null,
    title,
    summary: '',
    level: 0,
    sectionNumber: '',
    status: 'not_started',
    targetPages: 1,
    wordBudget: WORDS_PER_PAGE,
    actualWords: 0,
    equationDensityLevel,
    mathLevel: 'rigorous',
    subPrompt: null,
    contentMarkdown: '',
    contentLatex: '',
    ragCitations: [],
    reviewerScore: null,
    reviewerNotes: null,
    contentLocked: false,
    sourceScope: 'inherit',
    sourceIds: [],
    createdAt: now,
    updatedAt: now,
  };
}

export interface OutlineEditor {
  create: (title: string, placement: Placement, id?: string) => string;
  update: (nodeId: string, body: Pick<OutlineNodeUpdate, 'title' | 'summary' | 'targetPages'>) => void;
  place: (nodeId: string, placement: Placement) => void;
  remove: (nodeId: string) => void;
  fitBudget: () => void;
  undo: () => void;
  redo: () => void;
  canUndo: boolean;
  canRedo: boolean;
}

/**
 * The tree editor's commands (issue #185): optimistic, queued, undoable. Field edits record their
 * previous values; structural edits record the structure before and after them, so undo and redo
 * are one `PUT /outline` that keeps every node's content (and revives a deleted one).
 */
export function useOutlineEditor(projectId: string, equationDensityLevel: number): OutlineEditor {
  const queryClient = useQueryClient();
  const record = useOutlineHistory((state) => state.record);
  const clear = useOutlineHistory((state) => state.clear);
  const canUndo = useOutlineHistory((state) => (state.past[projectId]?.length ?? 0) > 0);
  const canRedo = useOutlineHistory((state) => (state.future[projectId]?.length ?? 0) > 0);

  const current = useCallback(
    () => queryClient.getQueryData<Page<OutlineNode>>(outline.flat(projectId).queryKey)?.items ?? [],
    [queryClient, projectId],
  );

  const run = useCallback(
    (task: () => Promise<unknown>, failure: string) =>
      enqueue(queryClient, projectId, task, failure, () => clear(projectId)),
    [queryClient, projectId, clear],
  );

  const path = useMemo(() => ({ path: { project_id: projectId } }), [projectId]);

  const patch = useCallback(
    (nodeId: string, body: OutlineNodeUpdate, failure: string) => {
      patchFlat(queryClient, projectId, (items) =>
        items.map((item) =>
          item.id === nodeId
            ? {
                ...item,
                ...(body.title !== undefined && body.title !== null ? { title: body.title } : {}),
                ...(body.summary !== undefined && body.summary !== null ? { summary: body.summary } : {}),
                ...(body.targetPages !== undefined && body.targetPages !== null
                  ? { targetPages: body.targetPages, wordBudget: Math.round(body.targetPages * WORDS_PER_PAGE) }
                  : {}),
              }
            : item,
        ),
      );
      void run(
        () =>
          unwrap(
            apiClient.PATCH('/api/v1/projects/{project_id}/outline/{node_id}', {
              params: { path: { project_id: projectId, node_id: nodeId } },
              body,
            }),
          ),
        failure,
      );
    },
    [queryClient, projectId, run],
  );

  const putStructure = useCallback(
    (body: OutlineTreeReplace) =>
      run(
        () => unwrap(apiClient.PUT('/api/v1/projects/{project_id}/outline', { params: path, body })),
        'Could not restore the outline',
      ),
    [run, path],
  );

  const structural = useCallback(
    (apply: (items: OutlineNode[]) => OutlineNode[], request: () => Promise<unknown>, failure: string) => {
      const before = structureSnapshot(current());
      patchFlat(queryClient, projectId, apply);
      record(projectId, { kind: 'structure', before, after: structureSnapshot(current()) });
      void run(request, failure);
    },
    [current, queryClient, projectId, record, run],
  );

  const create = useCallback(
    (title: string, placement: Placement, id: string = crypto.randomUUID()) => {
      structural(
        (items) => applyInsert(items, newNode(id, title, placement, equationDensityLevel), placement),
        () =>
          unwrap(
            apiClient.POST('/api/v1/projects/{project_id}/outline', {
              params: path,
              body: { id, title, ...placement },
            }),
          ),
        'Could not add the section',
      );
      return id;
    },
    [structural, equationDensityLevel, path],
  );

  const update = useCallback(
    (nodeId: string, body: Pick<OutlineNodeUpdate, 'title' | 'summary' | 'targetPages'>) => {
      const node = current().find((item) => item.id === nodeId);
      if (!node) return;
      const before: OutlineNodeUpdate = {};
      if (body.title !== undefined) before.title = node.title;
      if (body.summary !== undefined) before.summary = node.summary;
      if (body.targetPages !== undefined) before.targetPages = node.targetPages;
      record(projectId, { kind: 'field', nodeId, before, after: body });
      patch(nodeId, body, 'Could not save the change');
    },
    [current, record, projectId, patch],
  );

  const place = useCallback(
    (nodeId: string, placement: Placement) =>
      structural(
        (items) => applyPlacement(items, nodeId, placement),
        () =>
          unwrap(
            apiClient.PATCH('/api/v1/projects/{project_id}/outline/{node_id}', {
              params: { path: { project_id: projectId, node_id: nodeId } },
              body: placement,
            }),
          ),
        'Could not move the section',
      ),
    [structural, projectId],
  );

  const replay = useCallback(
    (entry: OutlineHistoryEntry, side: 'before' | 'after') => {
      if (entry.kind === 'field') patch(entry.nodeId, entry[side], 'Could not undo the change');
      else void putStructure(entry[side]);
    },
    [patch, putStructure],
  );

  const undo = useCallback(() => {
    const entry = useOutlineHistory.getState().takeUndo(projectId);
    if (entry) replay(entry, 'before');
  }, [projectId, replay]);

  const redo = useCallback(() => {
    const entry = useOutlineHistory.getState().takeRedo(projectId);
    if (entry) replay(entry, 'after');
  }, [projectId, replay]);

  const remove = useCallback(
    (nodeId: string) => {
      const node = current().find((item) => item.id === nodeId);
      if (!node) return;
      structural(
        (items) => applyRemove(items, nodeId),
        () =>
          unwrap(
            apiClient.DELETE('/api/v1/projects/{project_id}/outline/{node_id}', {
              params: { path: { project_id: projectId, node_id: nodeId } },
            }),
          ),
        'Could not delete the section',
      );
      toast(node.title, { action: { label: 'Undo', onClick: () => undo() } });
    },
    [current, structural, projectId, undo],
  );

  const fitBudget = useCallback(() => {
    const before = structureSnapshot(current());
    void run(async () => {
      const page = await unwrap(
        apiClient.POST('/api/v1/projects/{project_id}/outline/fit-budget', { params: path }),
      );
      record(projectId, { kind: 'structure', before, after: structureSnapshot(page.items) });
    }, 'Could not fit the page budget');
  }, [current, run, path, record, projectId]);

  return { create, update, place, remove, fitBudget, undo, redo, canUndo, canRedo };
}
