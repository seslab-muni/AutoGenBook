import { useCallback, useMemo } from 'react';
import { useQueryClient, type QueryClient } from '@tanstack/react-query';
import { toast } from 'sonner';

import { ApiError, apiClient, unwrap, type FetchResult } from '@/api/client';
import { outline, patchFlat } from '@/api/queries/outline';
import { projectKeys } from '@/api/queries/keys';
import type { OutlineNode, OutlineNodeUpdate, OutlineTreeReplace, Page } from '@/api/types';
import {
  applyInsert,
  applyPlacement,
  applyRemove,
  placeholderNode,
  structureSnapshot,
  type Placement,
} from '@/features/outline/commands';
import { setOutlineBusy } from '@/features/outline/outline-activity';
import { STRUCTURE_LOCKED_MESSAGE } from '@/features/outline/components/outline-row';
import { useOutlineHistory, type OutlineHistoryEntry } from '@/stores/outline-history-store';

const WORDS_PER_PAGE = 350;

/**
 * One serial queue per project: the tree editor's writes reach the server in the order they were
 * made (an insert, then an indent of the new row, ...), each applied to the cache optimistically
 * first. The outline is refetched once the queue drains, never between two queued writes (the
 * background poll is off while the queue is busy, `outline-activity.ts`).
 */
const queues = new Map<string, { tail: Promise<void>; pending: number }>();

/**
 * The outline version (`ETag`) each project's last write of this tab produced: the `If-Match` of an
 * undo or redo, so one never overwrites a structure someone else changed since (412 instead).
 */
const versions = new Map<string, string>();

function problemText(error: unknown, fallback: string): string {
  const problem = error instanceof ApiError ? error.problem : undefined;
  return problem?.detail ?? problem?.title ?? fallback;
}

/** `unwrap`, remembering the outline version the response carries. */
async function tracked<T>(projectId: string, request: Promise<FetchResult<T>>): Promise<T> {
  return unwrap(
    request.then((result) => {
      const etag = result.response.headers.get('ETag');
      if (result.error === undefined && etag) versions.set(projectId, etag);
      return result;
    }),
  );
}

function enqueue(
  queryClient: QueryClient,
  projectId: string,
  task: () => Promise<unknown>,
  failure: string,
  onFailure: (error: unknown) => void,
): Promise<void> {
  const queue = queues.get(projectId) ?? { tail: Promise.resolve(), pending: 0 };
  queues.set(projectId, queue);
  queue.pending += 1;
  setOutlineBusy(projectId, 'queue', true);
  void queryClient.cancelQueries({ queryKey: projectKeys.outlineList(projectId, 'flat') });
  queue.tail = queue.tail
    .then(task)
    .then(
      () => undefined,
      (error: unknown) => {
        onFailure(error);
        toast.error(problemText(error, failure));
      },
    )
    .finally(() => {
      queue.pending -= 1;
      if (queue.pending === 0) {
        setOutlineBusy(projectId, 'queue', false);
        // What an outline edit changes: the outline, the project row (its version and totals), the
        // cards of removed sections and the citations they held. Not every query of the project: a
        // burst of edits refetching all of them ran past the API's rate limit (issue #255).
        void queryClient.invalidateQueries({ queryKey: projectKeys.outline(projectId) });
        void queryClient.invalidateQueries({
          queryKey: projectKeys.detail(projectId),
          exact: true,
        });
        void queryClient.invalidateQueries({ queryKey: projectKeys.comments(projectId) });
        void queryClient.invalidateQueries({ queryKey: projectKeys.citations(projectId) });
      }
    });
  return queue.tail;
}

export interface OutlineEditor {
  create: (title: string, placement: Placement, id?: string) => string;
  update: (nodeId: string, body: Pick<OutlineNodeUpdate, 'title' | 'targetPages'>) => void;
  place: (nodeId: string, placement: Placement) => void;
  remove: (nodeId: string) => void;
  fitBudget: () => void;
  /** Apply an import or proposal draft (`PUT /outline` + `If-Match`); undoable as one edit. */
  applyDraft: (
    body: OutlineTreeReplace,
    etag: string | null,
  ) => Promise<'applied' | 'stale' | 'failed'>;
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
export function useOutlineEditor(
  projectId: string,
  equationDensityLevel: number,
  structuralEditsDisabled: boolean,
): OutlineEditor {
  const queryClient = useQueryClient();
  const record = useOutlineHistory((state) => state.record);
  const clear = useOutlineHistory((state) => state.clear);
  const canUndo = useOutlineHistory((state) => (state.past[projectId]?.length ?? 0) > 0);
  const canRedo = useOutlineHistory((state) => (state.future[projectId]?.length ?? 0) > 0);

  const current = useCallback(
    () =>
      queryClient.getQueryData<Page<OutlineNode>>(outline.flat(projectId).queryKey)?.items ?? [],
    [queryClient, projectId],
  );

  /** Queue a write; a failed one clears the history (its entries no longer match the server). */
  const run = useCallback(
    (task: () => Promise<unknown>, failure: string, keepHistory = false) =>
      enqueue(queryClient, projectId, task, failure, () => {
        if (!keepHistory) clear(projectId);
      }),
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
                ...(body.targetPages !== undefined && body.targetPages !== null
                  ? {
                      targetPages: body.targetPages,
                      wordBudget: Math.round(body.targetPages * WORDS_PER_PAGE),
                    }
                  : {}),
              }
            : item,
        ),
      );
      void run(
        () =>
          tracked(
            projectId,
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

  /** Undo/redo of a structural edit: conditional on the version this tab's last write left. */
  const putStructure = useCallback(
    (body: OutlineTreeReplace) =>
      run(() => {
        const version = versions.get(projectId);
        return tracked(
          projectId,
          apiClient.PUT('/api/v1/projects/{project_id}/outline', {
            params: path,
            body,
            ...(version ? { headers: { 'If-Match': version } } : {}),
          }),
        ).catch((error: unknown) => {
          if (error instanceof ApiError && error.status === 412) {
            throw new ApiError({
              status: 412,
              problem: {
                type: 'about:blank',
                title: 'Changed elsewhere',
                status: 412,
                instance: '',
                detail:
                  'The outline changed elsewhere since this edit, so it cannot be undone here.',
              },
              url: '',
            });
          }
          throw error;
        });
      }, 'Could not restore the outline'),
    [run, path, projectId],
  );

  const structural = useCallback(
    (
      apply: (items: OutlineNode[]) => OutlineNode[],
      request: () => Promise<unknown>,
      failure: string,
    ): OutlineHistoryEntry => {
      const before = structureSnapshot(current());
      patchFlat(queryClient, projectId, apply);
      const entry: OutlineHistoryEntry = {
        kind: 'structure',
        before,
        after: structureSnapshot(current()),
      };
      record(projectId, entry);
      void run(request, failure);
      return entry;
    },
    [current, queryClient, projectId, record, run],
  );

  const create = useCallback(
    (title: string, placement: Placement, id: string = crypto.randomUUID()) => {
      structural(
        (items) =>
          applyInsert(
            items,
            placeholderNode(id, title, placement, equationDensityLevel),
            placement,
          ),
        () =>
          tracked(
            projectId,
            apiClient.POST('/api/v1/projects/{project_id}/outline', {
              params: path,
              body: { id, title, ...placement },
            }),
          ),
        'Could not add the section',
      );
      return id;
    },
    [structural, equationDensityLevel, path, projectId],
  );

  const update = useCallback(
    (nodeId: string, body: Pick<OutlineNodeUpdate, 'title' | 'targetPages'>) => {
      const node = current().find((item) => item.id === nodeId);
      if (!node) return;
      const before: OutlineNodeUpdate = {};
      if (body.title !== undefined) before.title = node.title;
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
          tracked(
            projectId,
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

  /** A structural undo while a run is active would only be refused by the server (409). */
  const blocked = useCallback(
    (entry: OutlineHistoryEntry | undefined) => {
      if (!entry || entry.kind !== 'structure' || !structuralEditsDisabled) return false;
      toast.error(STRUCTURE_LOCKED_MESSAGE);
      return true;
    },
    [structuralEditsDisabled],
  );

  const undo = useCallback(() => {
    const history = useOutlineHistory.getState();
    if (blocked(history.past[projectId]?.at(-1))) return;
    const entry = history.takeUndo(projectId);
    if (entry) replay(entry, 'before');
  }, [projectId, replay, blocked]);

  const redo = useCallback(() => {
    const history = useOutlineHistory.getState();
    if (blocked(history.future[projectId]?.at(-1))) return;
    const entry = history.takeRedo(projectId);
    if (entry) replay(entry, 'after');
  }, [projectId, replay, blocked]);

  const remove = useCallback(
    (nodeId: string) => {
      const node = current().find((item) => item.id === nodeId);
      if (!node) return;
      const entry = structural(
        (items) => applyRemove(items, nodeId),
        () =>
          tracked(
            projectId,
            apiClient.DELETE('/api/v1/projects/{project_id}/outline/{node_id}', {
              params: { path: { project_id: projectId, node_id: nodeId } },
            }),
          ),
        'Could not delete the section',
      );
      // The toast undoes this delete only while it is still the latest edit.
      toast(node.title, {
        action: {
          label: 'Undo',
          onClick: () => {
            if (useOutlineHistory.getState().past[projectId]?.at(-1) === entry) undo();
          },
        },
      });
    },
    [current, structural, projectId, undo],
  );

  const fitBudget = useCallback(() => {
    // Recorded at the click, in order with the edits around it; what it produced is filled in
    // when the server answers (undo before that restores the budgets as they were).
    const items = current();
    const entry: OutlineHistoryEntry = {
      kind: 'structure',
      before: structureSnapshot(items, { withPages: true }),
      after: structureSnapshot(items, { withPages: true }),
    };
    record(projectId, entry);
    void run(async () => {
      const page = await tracked(
        projectId,
        apiClient.POST('/api/v1/projects/{project_id}/outline/fit-budget', { params: path }),
      );
      entry.after = structureSnapshot(page.items, { withPages: true });
    }, 'Could not fit the page budget');
  }, [current, run, path, record, projectId]);

  const applyDraft = useCallback(
    (body: OutlineTreeReplace, etag: string | null) =>
      new Promise<'applied' | 'stale' | 'failed'>((resolve) => {
        // An import can change briefs and budgets too: its undo restores them.
        const before = structureSnapshot(current(), { withPages: true, withSummaries: true });
        void run(
          async () => {
            try {
              const page = await tracked(
                projectId,
                apiClient.PUT('/api/v1/projects/{project_id}/outline', {
                  params: path,
                  body,
                  ...(etag ? { headers: { 'If-Match': etag } } : {}),
                }),
              );
              record(projectId, {
                kind: 'structure',
                before,
                after: structureSnapshot(page.items, { withPages: true, withSummaries: true }),
              });
              resolve('applied');
            } catch (error) {
              resolve(error instanceof ApiError && error.status === 412 ? 'stale' : 'failed');
              throw error;
            }
            // A refused Apply (the outline changed) changed nothing: the history still holds.
          },
          'Could not apply the outline',
          true,
        );
      }),
    [current, run, path, projectId, record],
  );

  return { create, update, place, remove, fitBudget, applyDraft, undo, redo, canUndo, canRedo };
}
