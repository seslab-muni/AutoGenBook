import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type KeyboardEvent,
  type ReactNode,
} from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import {
  ChevronsDownUp,
  ChevronsUpDown,
  ListTree,
  Lock,
  LockOpen,
  FileInput,
  Plus,
  Redo2,
  Scale,
  Search,
  Undo2,
  X,
} from 'lucide-react';
import { toast } from 'sonner';

import { ApiError } from '@/api/client';
import { projectKeys } from '@/api/queries/keys';
import { outline, useUnlockAllOutlineMutation } from '@/api/queries/outline';
import type { OutlineNode } from '@/api/types';
import { ConfirmDialog } from '@/components/confirm-dialog';
import { EmptyState } from '@/components/empty-state';
import { PaneStatusBar } from '@/components/layout/pane-status-bar';
import { PaneToolbar } from '@/components/layout/pane-toolbar';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip';
import {
  applyInsert,
  budgetMismatch,
  depthLimitMessage,
  pagesTotal,
  placeholderNode,
  planDrop,
  planIndent,
  planNewSibling,
  planOutdent,
  planShift,
  visibleOrder,
  type DropPosition,
  type Placement,
} from '@/features/outline/commands';
import { OutlineDraftTree } from '@/features/outline/components/outline-draft-tree';
import {
  OutlineRow,
  STRUCTURE_LOCKED_MESSAGE,
  type CommitIntent,
  type OutlineRowActions,
  type StructuralCommand,
} from '@/features/outline/components/outline-row';
import { matchesShortcut, shortcutLabel } from '@/features/commands/bindings';
import { useRegisterCommands, type Command } from '@/features/commands/registry';
import { lockedNodes } from '@/features/outline/content-lock';
import { openRowMenu } from '@/features/outline/row-menu';
import { setOutlineBusy } from '@/features/outline/outline-activity';
import { useOutlineEditor } from '@/features/outline/hooks/use-outline-editor';
import { useOutlineProposal, usePollProposal } from '@/features/outline/hooks/use-outline-proposal';
import {
  ancestorIds,
  buildTree,
  childrenOf,
  depthOf,
  descendantIds,
  filterTree,
  nodeMatches,
  type OutlineTree,
} from '@/features/outline/model';
import { useProjectRuns } from '@/features/runs/hooks/use-project-runs';
import { useOutlineDraftStore, useProjectDraft } from '@/stores/outline-draft-store';
import { useOutlineStore } from '@/stores/outline-store';

/** Outlines above this size default to collapsed on first load (issue #115). */
const SEED_COLLAPSE_THRESHOLD = 30;
/** Debounce for the filter input so typing on a large tree doesn't re-filter every keystroke. */
const FILTER_DEBOUNCE_MS = 150;

/** Ids of every node in `flat` that has at least one child — shared by the seed and collapse-all paths. */
function nodesWithChildrenIds(flat: readonly OutlineNode[]): string[] {
  return flat
    .filter((node) => flat.some((child) => child.parentId === node.id))
    .map((node) => node.id);
}

interface OutlinePaneProps {
  projectId: string;
  maxOutlineLevels: number;
  totalPagesBudget: number;
  equationFrequencyLevel: number;
  selectedNodeId: string | null;
  onSelectNode: (nodeId: string | null) => void;
  /** Select a section and open its Chapter options on the brief (the editor header's popover). */
  onEditBrief: (nodeId: string) => void;
}

/** A new row being named: it exists on the server only once its title is committed. */
interface PendingRow {
  id: string;
  title: string;
  placement: Placement;
}

function ToolbarIcon({
  label,
  tooltip = label,
  onClick,
  disabled,
  children,
}: {
  label: string;
  tooltip?: string;
  onClick: () => void;
  disabled?: boolean;
  children: ReactNode;
}) {
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <Button
          type="button"
          variant="ghost"
          size="icon-sm"
          aria-label={label}
          aria-disabled={disabled || undefined}
          onClick={() => {
            if (!disabled) onClick();
          }}
          className={disabled ? 'opacity-40' : undefined}
        >
          {children}
        </Button>
      </TooltipTrigger>
      <TooltipContent>{tooltip}</TooltipContent>
    </Tooltip>
  );
}

/**
 * The outline as a keyboard-first tree editor (issue #185). Arrow keys move the selection and
 * expand/collapse; Enter or F2 renames; Alt+Enter opens the section's brief (Chapter options); while renaming, Enter saves and opens a new sibling, Tab /
 * Shift+Tab indent / outdent, Backspace in an empty title removes the row, Escape cancels.
 * Alt+arrows move and indent the selected row, Delete removes it (Undo in the toast), Ctrl+Z /
 * Ctrl+Shift+Z undo and redo; rows can be dragged. Every write is optimistic and queued
 * (`useOutlineEditor`).
 */
export function OutlinePane({
  projectId,
  maxOutlineLevels,
  totalPagesBudget,
  equationFrequencyLevel,
  selectedNodeId,
  onSelectNode,
  onEditBrief,
}: OutlinePaneProps) {
  const { data } = useQuery(outline.flat(projectId));
  const flat = useMemo(() => data?.items ?? [], [data]);

  const [pending, setPending] = useState<PendingRow | null>(null);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [dragId, setDragId] = useState<string | null>(null);
  const [dropTarget, setDropTarget] = useState<{ nodeId: string; position: DropPosition } | null>(
    null,
  );
  const displayFlat = useMemo(
    () =>
      pending
        ? applyInsert(
            flat,
            placeholderNode(pending.id, pending.title, pending.placement, equationFrequencyLevel),
            pending.placement,
          )
        : flat,
    [flat, pending, equationFrequencyLevel],
  );
  const tree = useMemo(() => buildTree(displayFlat), [displayFlat]);
  const treeRef = useRef<HTMLDivElement>(null);

  const collapsedArray = useOutlineStore((state) => state.collapsedByProject[projectId]);
  const collapsedIds = useMemo(() => new Set(collapsedArray ?? []), [collapsedArray]);
  const toggleCollapsed = useOutlineStore((state) => state.toggleCollapsed);
  const expand = useOutlineStore((state) => state.expand);
  const seedCollapsed = useOutlineStore((state) => state.seedCollapsed);
  const seeded = useOutlineStore((state) => Boolean(state.seededByProject[projectId]));
  const expandAllAction = useOutlineStore((state) => state.expandAll);
  const collapseAllAction = useOutlineStore((state) => state.collapseAll);

  const draft = useProjectDraft(projectId);
  const proposal = useOutlineProposal(projectId);
  usePollProposal(projectId);
  const queryClient = useQueryClient();
  const patchDraft = useOutlineDraftStore((state) => state.patch);
  const [unlockAllOpen, setUnlockAllOpen] = useState(false);
  const [filterInput, setFilterInput] = useState('');
  const [filterQuery, setFilterQuery] = useState('');
  const lockedCount = useMemo(() => lockedNodes(flat).length, [flat]);
  const unlockAllMutation = useUnlockAllOutlineMutation(projectId);
  const total = useMemo(() => pagesTotal(flat), [flat]);
  // A budget an outline doesn't add up to is shown, never silently rewritten: fitting is a click.
  const offBudget = useMemo(() => budgetMismatch(flat, totalPagesBudget), [flat, totalPagesBudget]);

  useEffect(() => {
    const timer = setTimeout(() => setFilterQuery(filterInput), FILTER_DEBOUNCE_MS);
    return () => clearTimeout(timer);
  }, [filterInput]);

  const isFiltering = filterQuery.trim().length > 0;
  const filteredTree = useMemo(() => filterTree(tree, filterQuery), [tree, filterQuery]);
  // Walks the already-pruned `filteredTree` rather than re-scanning all of `flat`.
  const matchCount = useMemo(() => {
    if (!isFiltering) return flat.length;
    let count = 0;
    function walk(nodes: readonly OutlineTree[]) {
      for (const entry of nodes) {
        if (nodeMatches(entry.node, filterQuery)) count += 1;
        walk(entry.children);
      }
    }
    walk(filteredTree);
    return count;
  }, [flat.length, isFiltering, filteredTree, filterQuery]);

  const { runningRun, activeRuns, sectionNodeIds } = useProjectRuns(projectId);
  // The backend rejects every structural outline write (create/delete/move) with 409 while the
  // project has any queued/running run (`OutlineService._reject_if_run_active`, issue #74).
  const structuralEditsDisabled = activeRuns.length > 0;
  const editor = useOutlineEditor(projectId, equationFrequencyLevel, structuralEditsDisabled);

  // A title being typed keeps the background poll off (`outline-activity.ts`).
  useEffect(() => {
    setOutlineBusy(projectId, 'typing', editingId !== null);
    return () => setOutlineBusy(projectId, 'typing', false);
  }, [projectId, editingId]);

  // Only `runningRun` can actually be mid-draft — a queued run hasn't started producing sections.
  const isGenerating = useCallback(
    (node: OutlineNode) => {
      if (!runningRun) return false;
      if (runningRun.kind === 'regenerate_section') return runningRun.targetNodeId === node.id;
      if (runningRun.kind === 'full') return !sectionNodeIds.has(node.cliKey ?? node.id);
      return false;
    },
    [runningRun, sectionNodeIds],
  );

  // Auto-expand the path to the selected node whenever the selection changes.
  useEffect(() => {
    if (selectedNodeId && flat.length > 0) {
      expand(projectId, ancestorIds(selectedNodeId, flat));
    }
  }, [selectedNodeId, flat, projectId, expand]);

  // One-time default-collapse for a large outline on first load — no-ops once seeded.
  useEffect(() => {
    if (seeded || flat.length <= SEED_COLLAPSE_THRESHOLD) return;
    const keepExpanded = selectedNodeId ? ancestorIds(selectedNodeId, flat) : [];
    seedCollapsed(projectId, nodesWithChildrenIds(flat), keepExpanded);
  }, [seeded, flat, projectId, selectedNodeId, seedCollapsed]);

  // While filtering, ignore the persisted collapsed set entirely instead of mutating it.
  const isCollapsed = useCallback(
    (nodeId: string) => !isFiltering && collapsedIds.has(nodeId),
    [collapsedIds, isFiltering],
  );

  const refuseStructural = useCallback(() => {
    if (!structuralEditsDisabled) return false;
    toast.error(STRUCTURE_LOCKED_MESSAGE);
    return true;
  }, [structuralEditsDisabled]);

  const openPending = useCallback(
    (placement: Placement) => {
      if (refuseStructural()) return;
      setFilterInput('');
      setFilterQuery('');
      if (placement.parentId) expand(projectId, [placement.parentId]);
      const id = crypto.randomUUID();
      setPending({ id, title: '', placement });
      setEditingId(id);
    },
    [refuseStructural, expand, projectId],
  );

  // Focus follows the keyboard explicitly (never an effect on selection, which would pull focus
  // out of a title being typed whenever the row re-renders).
  const focusRow = useCallback((nodeId: string) => {
    requestAnimationFrame(() =>
      treeRef.current
        ?.querySelector<HTMLElement>(`[role="treeitem"][data-node-id="${nodeId}"]`)
        ?.focus(),
    );
  }, []);
  const focusTree = useCallback(() => {
    requestAnimationFrame(() =>
      treeRef.current?.querySelector<HTMLElement>('[role="treeitem"][tabindex="0"]')?.focus(),
    );
  }, []);

  const neighbourOf = useCallback(
    (nodeId: string) => {
      const order = visibleOrder(displayFlat, isCollapsed);
      const index = order.findIndex((node) => node.id === nodeId);
      return order[index - 1]?.id ?? order[index + 1]?.id ?? null;
    },
    [displayFlat, isCollapsed],
  );

  const removeNode = useCallback(
    (nodeId: string) => {
      if (refuseStructural()) return;
      const gone = descendantIds(nodeId, flat);
      gone.add(nodeId);
      const order = visibleOrder(displayFlat, isCollapsed);
      const index = order.findIndex((node) => node.id === nodeId);
      const next =
        order
          .slice(0, Math.max(index, 0))
          .reverse()
          .find((node) => !gone.has(node.id)) ??
        order.slice(index + 1).find((node) => !gone.has(node.id));
      editor.remove(nodeId);
      if (selectedNodeId === null || gone.has(selectedNodeId)) {
        onSelectNode(next?.id ?? null);
        if (next) focusRow(next.id);
      } else {
        focusRow(selectedNodeId);
      }
    },
    [
      refuseStructural,
      flat,
      displayFlat,
      isCollapsed,
      editor,
      selectedNodeId,
      onSelectNode,
      focusRow,
    ],
  );

  const structural = useCallback(
    (nodeId: string, command: StructuralCommand) => {
      if (refuseStructural() || isFiltering) return;
      const placement =
        command === 'indent'
          ? planIndent(nodeId, flat, maxOutlineLevels)
          : command === 'outdent'
            ? planOutdent(nodeId, flat)
            : planShift(nodeId, command === 'up' ? -1 : 1, flat);
      if (!placement) return;
      if (placement.parentId) expand(projectId, [placement.parentId]);
      editor.place(nodeId, placement);
    },
    [refuseStructural, isFiltering, flat, maxOutlineLevels, expand, projectId, editor],
  );

  const commitTitle = useCallback(
    (nodeId: string, raw: string, intent: CommitIntent) => {
      const title = raw.trim();
      if (pending && nodeId === pending.id) {
        if (intent === 'indent' || intent === 'outdent') {
          const placement =
            intent === 'indent'
              ? planIndent(nodeId, displayFlat, maxOutlineLevels)
              : planOutdent(nodeId, displayFlat);
          if (placement) {
            if (placement.parentId) expand(projectId, [placement.parentId]);
            setPending({ ...pending, title: raw, placement });
          }
          return;
        }
        setPending(null);
        setEditingId(null);
        if (!title) {
          focusTree();
          return;
        }
        editor.create(title, pending.placement, pending.id);
        onSelectNode(pending.id);
        if (intent === 'enter') {
          openPending({
            parentId: pending.placement.parentId,
            orderIndex: pending.placement.orderIndex + 1,
          });
        } else {
          focusTree();
        }
        return;
      }
      const node = flat.find((item) => item.id === nodeId);
      if (node && title && title !== node.title) editor.update(nodeId, { title });
      if (intent === 'indent' || intent === 'outdent') {
        structural(nodeId, intent);
        return;
      }
      setEditingId(null);
      if (intent === 'enter') openPending(planNewSibling(nodeId, flat));
      else focusTree();
    },
    [
      pending,
      displayFlat,
      maxOutlineLevels,
      expand,
      projectId,
      editor,
      onSelectNode,
      openPending,
      flat,
      structural,
      focusTree,
    ],
  );

  const handleKeyDown = useCallback(
    (event: KeyboardEvent<HTMLDivElement>) => {
      const key = event.nativeEvent;
      if (matchesShortcut(key, 'outline.undo')) {
        event.preventDefault();
        editor.undo();
        return;
      }
      if (matchesShortcut(key, 'outline.redo')) {
        event.preventDefault();
        editor.redo();
        return;
      }
      const row = (event.target as HTMLElement).closest<HTMLElement>('[role="treeitem"]');
      if (!row || row !== event.target) return;
      const nodeId = row.dataset.nodeId;
      if (!nodeId) return;
      const order = visibleOrder(displayFlat, isCollapsed);
      const index = order.findIndex((node) => node.id === nodeId);
      const node = order[index];
      if (!node) return;
      const hasChildren = childrenOf(nodeId, displayFlat).length > 0;
      const select = (target: OutlineNode | undefined) => {
        if (!target) return;
        onSelectNode(target.id);
        focusRow(target.id);
      };
      let handled = true;
      // The commands (their keys are in `BINDINGS`), then the tree's own navigation.
      if (matchesShortcut(key, 'outline.moveUp')) structural(nodeId, 'up');
      else if (matchesShortcut(key, 'outline.moveDown')) structural(nodeId, 'down');
      else if (matchesShortcut(key, 'outline.indent')) structural(nodeId, 'indent');
      else if (matchesShortcut(key, 'outline.outdent')) structural(nodeId, 'outdent');
      else if (matchesShortcut(key, 'outline.brief')) onEditBrief(nodeId);
      else if (matchesShortcut(key, 'outline.menu')) openRowMenu(row);
      else if (matchesShortcut(key, 'outline.rename') && !isFiltering) setEditingId(nodeId);
      else if (matchesShortcut(key, 'outline.delete')) removeNode(nodeId);
      // Alt with an arrow is a move; with other modifiers too it is nothing, not a step.
      else if (event.altKey) handled = false;
      else if (event.key === 'ArrowUp') select(order[index - 1]);
      else if (event.key === 'ArrowDown') select(order[index + 1]);
      else if (event.key === 'Home') select(order[0]);
      else if (event.key === 'End') select(order.at(-1));
      else if (event.key === 'ArrowRight') {
        if (hasChildren && isCollapsed(nodeId)) toggleCollapsed(projectId, nodeId);
        else if (hasChildren) select(childrenOf(nodeId, displayFlat)[0]);
      } else if (event.key === 'ArrowLeft') {
        if (hasChildren && !isCollapsed(nodeId)) toggleCollapsed(projectId, nodeId);
        else if (node.parentId) select(displayFlat.find((item) => item.id === node.parentId));
      } else handled = false;
      if (handled) event.preventDefault();
    },
    [
      editor,
      displayFlat,
      isCollapsed,
      focusRow,
      onSelectNode,
      structural,
      toggleCollapsed,
      projectId,
      isFiltering,
      removeNode,
      onEditBrief,
    ],
  );

  const actions: OutlineRowActions = useMemo(
    () => ({
      onSelect: onSelectNode,
      onToggleCollapse: (nodeId) => toggleCollapsed(projectId, nodeId),
      // The row disables both at the depth limit; the guard keeps any other caller from asking.
      onAddChild: (parentId) => {
        if (depthOf(parentId, flat) >= maxOutlineLevels) return;
        openPending({ parentId, orderIndex: childrenOf(parentId, flat).length });
      },
      onDelete: removeNode,
      onStructural: structural,
      onStartEdit: (nodeId) => {
        onSelectNode(nodeId);
        setEditingId(nodeId);
      },
      onCommitTitle: commitTitle,
      onCancelEdit: (nodeId) => {
        if (pending?.id === nodeId) setPending(null);
        setEditingId(null);
        focusTree();
      },
      onErase: (nodeId) => {
        if (pending?.id === nodeId) {
          setEditingId(null);
          setPending(null);
          onSelectNode(neighbourOf(nodeId));
          focusTree();
          return;
        }
        // Backspace in an emptied title removes only a row with nothing in it: a section with
        // sub-sections or text goes only by Delete.
        const node = flat.find((item) => item.id === nodeId);
        if (!node || childrenOf(nodeId, flat).length > 0 || node.contentMarkdown.trim()) return;
        setEditingId(null);
        removeNode(nodeId);
      },
      onUpdate: (nodeId, body) => editor.update(nodeId, body),
      onEditBrief,
      onPropose: (nodeId) => {
        if (depthOf(nodeId, flat) < maxOutlineLevels) void proposal.start({ nodeId });
      },
      onDragStart: setDragId,
      onDragOver: (nodeId, position) => {
        const ok =
          dragId !== null &&
          !structuralEditsDisabled &&
          planDrop(dragId, nodeId, position, flat, maxOutlineLevels) !== null;
        // dragover fires continuously: only a change of target re-renders the rows.
        setDropTarget((previous) =>
          ok
            ? previous?.nodeId === nodeId && previous.position === position
              ? previous
              : { nodeId, position }
            : null,
        );
        return ok;
      },
      onDrop: (nodeId, position) => {
        const placement = dragId
          ? planDrop(dragId, nodeId, position, flat, maxOutlineLevels)
          : null;
        if (dragId && placement && !refuseStructural()) {
          if (placement.parentId) expand(projectId, [placement.parentId]);
          editor.place(dragId, placement);
        }
        setDragId(null);
        setDropTarget(null);
      },
      onDragEnd: () => {
        setDragId(null);
        setDropTarget(null);
      },
    }),
    [
      onSelectNode,
      onEditBrief,
      proposal,
      toggleCollapsed,
      projectId,
      openPending,
      flat,
      removeNode,
      structural,
      commitTitle,
      pending,
      focusTree,
      neighbourOf,
      editor,
      dragId,
      structuralEditsDisabled,
      maxOutlineLevels,
      refuseStructural,
      expand,
    ],
  );

  // One row is always in the tab order: the selected one when it is visible, else the first.
  const tabStopId = useMemo(() => {
    const order = visibleOrder(displayFlat, isCollapsed);
    return order.some((node) => node.id === selectedNodeId)
      ? selectedNodeId
      : (order[0]?.id ?? null);
  }, [displayFlat, isCollapsed, selectedNodeId]);

  const addChapter = useCallback(
    () => openPending({ parentId: null, orderIndex: childrenOf(null, flat).length }),
    [openPending, flat],
  );
  const addChapterDisabledReason =
    maxOutlineLevels < 1
      ? depthLimitMessage(maxOutlineLevels)
      : structuralEditsDisabled
        ? STRUCTURE_LOCKED_MESSAGE
        : undefined;

  // The pane's own commands (the selected row registers the section's).
  const commands = useMemo<readonly Command[]>(
    () => [
      {
        id: 'outline.undo',
        title: 'Undo outline edit',
        group: 'Outline',
        disabledReason: editor.canUndo ? undefined : 'Nothing to undo.',
        run: editor.undo,
      },
      {
        id: 'outline.redo',
        title: 'Redo outline edit',
        group: 'Outline',
        disabledReason: editor.canRedo ? undefined : 'Nothing to redo.',
        run: editor.redo,
      },
      {
        id: 'outline.addChapter',
        title: 'Add chapter',
        group: 'Outline',
        disabledReason: addChapterDisabledReason,
        run: addChapter,
      },
    ],
    [
      editor.canUndo,
      editor.canRedo,
      editor.undo,
      editor.redo,
      addChapterDisabledReason,
      addChapter,
    ],
  );
  useRegisterCommands(commands);

  return (
    <>
      <PaneToolbar>
        <span className="text-xs font-semibold text-foreground">Outline</span>
        <div className="flex items-center gap-1">
          {lockedCount > 0 ? (
            <ToolbarIcon
              label="Unlock all"
              tooltip={`Unlock all — ${lockedCount} locked`}
              onClick={() => setUnlockAllOpen(true)}
            >
              <LockOpen className="size-3.5" />
            </ToolbarIcon>
          ) : null}
          <ToolbarIcon
            label="Undo outline edit"
            tooltip={`Undo (${shortcutLabel('outline.undo')})`}
            onClick={editor.undo}
            disabled={!editor.canUndo}
          >
            <Undo2 className="size-3.5" />
          </ToolbarIcon>
          <ToolbarIcon
            label="Redo outline edit"
            tooltip={`Redo (${shortcutLabel('outline.redo')})`}
            onClick={editor.redo}
            disabled={!editor.canRedo}
          >
            <Redo2 className="size-3.5" />
          </ToolbarIcon>
          {tree.length > 0 ? (
            <>
              <ToolbarIcon label="Expand all" onClick={() => expandAllAction(projectId)}>
                <ChevronsUpDown className="size-3.5" />
              </ToolbarIcon>
              <ToolbarIcon
                label="Collapse all"
                onClick={() => collapseAllAction(projectId, nodesWithChildrenIds(flat))}
              >
                <ChevronsDownUp className="size-3.5" />
              </ToolbarIcon>
            </>
          ) : null}
          <ToolbarIcon
            label="Import"
            tooltip={structuralEditsDisabled ? STRUCTURE_LOCKED_MESSAGE : 'Import'}
            onClick={() => {
              patchDraft(projectId, { open: true });
              // The draft is diffed against the outline as it is now: refresh what this tab shows.
              void queryClient.invalidateQueries({ queryKey: projectKeys.outline(projectId) });
            }}
            disabled={structuralEditsDisabled}
          >
            <FileInput className="size-3.5" />
          </ToolbarIcon>
          <ToolbarIcon
            label="Add chapter"
            tooltip={structuralEditsDisabled ? STRUCTURE_LOCKED_MESSAGE : 'Add chapter'}
            onClick={addChapter}
            disabled={Boolean(addChapterDisabledReason)}
          >
            <Plus className="size-3.5" />
          </ToolbarIcon>
        </div>
      </PaneToolbar>

      {tree.length > 0 && !draft.rows && !draft.proposal ? (
        <div className="flex items-center gap-1.5 border-b px-2 py-1.5">
          <div className="relative flex-1">
            <Search className="pointer-events-none absolute top-1/2 left-2 size-3.5 -translate-y-1/2 text-muted-foreground" />
            <Input
              value={filterInput}
              onChange={(event) => setFilterInput(event.target.value)}
              placeholder="Filter sections…"
              aria-label="Filter outline sections"
              className="h-7 pr-7 pl-7 text-xs"
            />
            {filterInput ? (
              <button
                type="button"
                aria-label="Clear filter"
                className="absolute top-1/2 right-1.5 -translate-y-1/2 rounded p-0.5 text-muted-foreground hover:bg-muted hover:text-foreground"
                onClick={() => setFilterInput('')}
              >
                <X className="size-3.5" />
              </button>
            ) : null}
          </div>
        </div>
      ) : null}

      {structuralEditsDisabled ? (
        <div className="flex items-center gap-2 border-b bg-warning/10 px-3 py-2 text-xs font-medium text-warning-foreground">
          <Lock className="size-3.5 shrink-0" />
          {STRUCTURE_LOCKED_MESSAGE}
        </div>
      ) : null}

      {draft.rows || draft.proposal ? (
        <OutlineDraftTree
          projectId={projectId}
          flat={flat}
          editor={editor}
          disabled={structuralEditsDisabled}
          onApplied={focusTree}
        />
      ) : (
        /* `role="tree"` only when actual `treeitem`s are rendered below (axe's
          `aria-required-children`, issue #23). */
        <div
          ref={treeRef}
          className="custom-scrollbar @container/outline flex-1 overflow-auto p-1.5"
          onKeyDown={handleKeyDown}
          {...(tree.length > 0 && !(isFiltering && filteredTree.length === 0)
            ? { role: 'tree', 'aria-label': 'Outline' }
            : {})}
        >
          {tree.length === 0 ? (
            <div className="flex h-full items-center justify-center text-muted-foreground/40">
              <ListTree aria-hidden="true" className="size-10" />
            </div>
          ) : isFiltering && filteredTree.length === 0 ? (
            <EmptyState
              icon={Search}
              title="No sections match"
              description={`No section title or number contains "${filterQuery.trim()}".`}
            />
          ) : (
            filteredTree.map((entry, index) => (
              <OutlineRow
                key={entry.node.id}
                posInSet={index + 1}
                setSize={filteredTree.length}
                projectId={projectId}
                entry={entry}
                flat={displayFlat}
                depth={0}
                maxOutlineLevels={maxOutlineLevels}
                selectedNodeId={selectedNodeId}
                tabStopId={tabStopId}
                editingId={editingId}
                pendingId={pending?.id ?? null}
                dropTarget={dropTarget}
                isCollapsed={isCollapsed}
                isGenerating={isGenerating}
                {...(isFiltering ? { highlightQuery: filterQuery.trim() } : {})}
                structuralEditsDisabled={structuralEditsDisabled}
                actions={actions}
              />
            ))
          )}
        </div>
      )}

      <PaneStatusBar>
        <span>
          {isFiltering
            ? `${matchCount} of ${flat.length} node${flat.length === 1 ? '' : 's'}`
            : `${flat.length} node${flat.length === 1 ? '' : 's'}`}
        </span>
        {lockedCount > 0 ? (
          <span
            className="flex items-center gap-1"
            title="Content-locked sections are kept as-is on the next run."
            data-testid="outline-locked-count"
          >
            <span aria-hidden="true">·</span>
            <Lock className="size-3" aria-hidden="true" />
            {lockedCount} locked
          </span>
        ) : null}
        {flat.length > 0 ? (
          <span className="ml-auto flex items-center gap-1" data-testid="outline-pages">
            <span
              className={offBudget ? 'font-medium text-warning-foreground' : undefined}
              title="Pages"
            >
              {total} / {totalPagesBudget}
            </span>
            {offBudget ? (
              <ToolbarIcon label="Fit to budget" onClick={editor.fitBudget}>
                <Scale className="size-3" />
              </ToolbarIcon>
            ) : null}
          </span>
        ) : null}
      </PaneStatusBar>

      <ConfirmDialog
        open={unlockAllOpen}
        onOpenChange={setUnlockAllOpen}
        title={`Unlock all ${lockedCount} locked section${lockedCount === 1 ? '' : 's'}?`}
        description="Their text stays exactly as it is now, but the next full run will regenerate every section instead of keeping these as-is."
        confirmLabel="Unlock all"
        tone="warning"
        onConfirm={() =>
          unlockAllMutation.mutate(undefined, {
            onSuccess: () => toast.success('All sections unlocked'),
            onError: (error) => {
              const problem = error instanceof ApiError ? error.problem : undefined;
              toast.error(problem?.detail ?? problem?.title ?? 'Could not unlock the sections');
            },
          })
        }
      />
    </>
  );
}
