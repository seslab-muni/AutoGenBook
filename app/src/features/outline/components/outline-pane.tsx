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
  BookA,
  ChevronsDownUp,
  ChevronsUpDown,
  CircleAlert,
  ListTree,
  Lock,
  LockOpen,
  FileInput,
  LayoutGrid,
  Plus,
  Redo2,
  Rows4,
  Scale,
  Search,
  TriangleAlert,
  Undo2,
  X,
  PanelLeftClose,
} from 'lucide-react';
import { toast } from 'sonner';

import { ApiError } from '@/api/client';
import { projectKeys } from '@/api/queries/keys';
import { digests } from '@/api/queries/digests';
import { outline, useUnlockAllOutlineMutation } from '@/api/queries/outline';
import type { OutlineNode } from '@/api/types';
import { ConfirmDialog } from '@/components/confirm-dialog';
import { EmptyState } from '@/components/empty-state';
import { chaptersWithText } from '@/features/digests/model';
import { notAllowedReason, useProjectAccess } from '@/features/projects/access';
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
  isSamePlace,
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
  type DigestBadge,
  type OutlineRowActions,
  type StructuralCommand,
} from '@/features/outline/components/outline-row';
import { matchesShortcut, shortcutLabel } from '@/features/commands/bindings';
import { useRegisterCommands, type Command } from '@/features/commands/registry';
import { CONTENT_UNLOCK_DURING_RUN_MESSAGE, lockedNodes } from '@/features/outline/content-lock';
import { AUTO_EXPAND_MS, autoScrollStep } from '@/features/outline/drop-zone';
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
  filterTreeByIssues,
  issueTotals,
  nodeMatches,
  treeNodeIds,
  type OutlineTree,
} from '@/features/outline/model';
import { useProjectRuns } from '@/features/runs/hooks/use-project-runs';
import { useOutlineDraftStore, useProjectDraft } from '@/stores/outline-draft-store';
import { useOutlineStore } from '@/stores/outline-store';
import { cn } from '@/lib/utils';
import { toggleOutlineDensity, useOutlineDensity, useUiStore } from '@/stores/ui-store';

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
  /** Issue #449: the project's chapter summaries are on - chapter rows show theirs, the glossary opens. */
  chapterDigests?: boolean;
  /** The chapter whose summary is open, or the glossary. */
  openDigestId?: string | null;
  glossaryOpen?: boolean;
  onOpenDigest?: (chapterId: string) => void;
  onOpenGlossary?: () => void;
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
  pressed,
  className,
  children,
}: {
  label: string;
  tooltip?: string;
  onClick: () => void;
  disabled?: boolean;
  pressed?: boolean;
  className?: string;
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
          aria-pressed={pressed}
          onClick={() => {
            if (!disabled) onClick();
          }}
          // (Smaller where the pane is narrow: the header row's controls and its close button fit
          // one row down to the pane's minimum width, #504.)
          className={cn(
            'shrink-0 @max-[21rem]:size-7 @max-[18rem]:size-6',
            disabled && 'opacity-40',
            className,
          )}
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
  chapterDigests = false,
  openDigestId = null,
  glossaryOpen = false,
  onOpenDigest,
  onOpenGlossary,
}: OutlinePaneProps) {
  const { data } = useQuery(outline.flat(projectId));
  const flat = useMemo(() => data?.items ?? [], [data]);
  const { data: digestList } = useQuery({ ...digests.list(projectId), enabled: chapterDigests });
  // Issue #484: nothing to summarise in a chapter without text - until it has some, no digest icon.
  const textChapters = useMemo(() => chaptersWithText(flat), [flat]);
  const digestState = useMemo(() => {
    const map = new Map<string, DigestBadge['state']>();
    for (const d of digestList ?? [])
      map.set(d.nodeId, d.stale ? 'stale' : d.origin === 'person' ? 'person' : 'system');
    return map;
  }, [digestList]);
  const hasDigestTargets = textChapters.size > 0 || digestState.size > 0;

  const [pending, setPending] = useState<PendingRow | null>(null);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [dragId, setDragId] = useState<string | null>(null);
  const density = useOutlineDensity();
  /** The row a drag is resting on, and since when (auto-expand of a collapsed section). */
  const dragHoverRef = useRef<{ nodeId: string; since: number } | null>(null);
  const [dropTarget, setDropTarget] = useState<{ nodeId: string; position: DropPosition } | null>(
    null,
  );
  /** The drag is over the empty end of the tree: it goes last among the chapters. */
  const [dropAtEnd, setDropAtEnd] = useState(false);
  const endDrag = useCallback(() => {
    dragHoverRef.current = null;
    setDragId(null);
    setDropTarget(null);
    setDropAtEnd(false);
  }, []);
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
  /** Show only the sections with open review issues (issue #310); off by itself once none are left. */
  const [onlyIssues, setOnlyIssues] = useState(false);
  const openModal = useUiStore((state) => state.openModal);
  const toggleOutline = useUiStore((state) => state.toggleOutline);
  const issues = useMemo(() => issueTotals(flat), [flat]);
  const hasIssues = issues.major + issues.minor > 0;
  // Once nothing is open the filter is off for good: issues a later run brings do not turn it on.
  if (onlyIssues && !hasIssues) setOnlyIssues(false);
  const issueFilter = onlyIssues && hasIssues;
  const lockedCount = useMemo(() => lockedNodes(flat).length, [flat]);
  const unlockAllMutation = useUnlockAllOutlineMutation(projectId);
  const total = useMemo(() => pagesTotal(flat), [flat]);
  // A budget an outline doesn't add up to is shown, never silently rewritten: fitting is a click.
  const offBudget = useMemo(() => budgetMismatch(flat, totalPagesBudget), [flat, totalPagesBudget]);

  useEffect(() => {
    const timer = setTimeout(() => setFilterQuery(filterInput), FILTER_DEBOUNCE_MS);
    return () => clearTimeout(timer);
  }, [filterInput]);

  const textFiltering = filterQuery.trim().length > 0;
  // Either filter: the rows show only what matches, every branch open, and nothing moves.
  const isFiltering = textFiltering || issueFilter;
  const filteredTree = useMemo(() => {
    const byText = filterTree(tree, filterQuery);
    return issueFilter ? filterTreeByIssues(byText, selectedNodeId) : byText;
  }, [tree, filterQuery, issueFilter, selectedNodeId]);
  const shownIds = useMemo(
    () => (isFiltering ? treeNodeIds(filteredTree) : null),
    [isFiltering, filteredTree],
  );
  // The nodes a filter is for (the path to them is shown too): matching the text, with open issues.
  const matchCount = useMemo(() => {
    if (!isFiltering) return flat.length;
    let count = 0;
    function walk(nodes: readonly OutlineTree[]) {
      for (const entry of nodes) {
        const { node } = entry;
        const ownIssues = (node.openMajorIssueCount ?? 0) + (node.openMinorIssueCount ?? 0);
        if ((!textFiltering || nodeMatches(node, filterQuery)) && (!issueFilter || ownIssues > 0))
          count += 1;
        walk(entry.children);
      }
    }
    walk(filteredTree);
    return count;
  }, [flat.length, isFiltering, textFiltering, issueFilter, filteredTree, filterQuery]);

  const { runningRun, activeRuns, sectionNodeIds } = useProjectRuns(projectId);
  // The backend rejects every structural outline write (create/delete/move) with 409 while the
  // project has any queued/running run (`OutlineService._reject_if_run_active`, issue #74).
  const structuralEditsDisabled = activeRuns.length > 0;
  // No lock is lifted while a full run is active (issue #364).
  const fullRunActive = activeRuns.some((run) => run.kind === 'full');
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

  // The rows in display order, only those shown while a filter is on: what the arrow keys walk.
  const shownOrder = useCallback(() => {
    const order = visibleOrder(displayFlat, isCollapsed);
    return shownIds ? order.filter((node) => shownIds.has(node.id)) : order;
  }, [displayFlat, isCollapsed, shownIds]);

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
      setOnlyIssues(false);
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
      const order = shownOrder();
      const index = order.findIndex((node) => node.id === nodeId);
      return order[index - 1]?.id ?? order[index + 1]?.id ?? null;
    },
    [shownOrder],
  );

  const removeNode = useCallback(
    (nodeId: string) => {
      if (refuseStructural()) return;
      const gone = descendantIds(nodeId, flat);
      gone.add(nodeId);
      const order = shownOrder();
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
    [refuseStructural, flat, shownOrder, editor, selectedNodeId, onSelectNode, focusRow],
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

  // Issue #341: a reviewer or reader navigates and filters the outline but changes nothing.
  const { can, role } = useProjectAccess();
  const editable = can.edit;
  const notAllowed = notAllowedReason(role);

  const handleKeyDown = useCallback(
    (event: KeyboardEvent<HTMLDivElement>) => {
      const key = event.nativeEvent;
      if (editable && matchesShortcut(key, 'outline.undo')) {
        event.preventDefault();
        editor.undo();
        return;
      }
      if (editable && matchesShortcut(key, 'outline.redo')) {
        event.preventDefault();
        editor.redo();
        return;
      }
      const row = (event.target as HTMLElement).closest<HTMLElement>('[role="treeitem"]');
      if (!row || row !== event.target) return;
      const nodeId = row.dataset.nodeId;
      if (!nodeId) return;
      const order = shownOrder();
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
      // The commands (their keys are in `BINDINGS`), then the tree's own navigation. A role that
      // may not edit (issue #341) keeps only the navigation.
      if (editable && matchesShortcut(key, 'outline.moveUp')) structural(nodeId, 'up');
      else if (editable && matchesShortcut(key, 'outline.moveDown')) structural(nodeId, 'down');
      else if (editable && matchesShortcut(key, 'outline.indent')) structural(nodeId, 'indent');
      else if (editable && matchesShortcut(key, 'outline.outdent')) structural(nodeId, 'outdent');
      else if (editable && matchesShortcut(key, 'outline.brief')) onEditBrief(nodeId);
      else if (editable && matchesShortcut(key, 'outline.menu')) openRowMenu(row);
      else if (editable && matchesShortcut(key, 'outline.rename') && !textFiltering)
        setEditingId(nodeId);
      else if (editable && matchesShortcut(key, 'outline.delete')) removeNode(nodeId);
      // Alt with an arrow is a move; with other modifiers too it is nothing, not a step.
      else if (event.altKey) handled = false;
      else if (event.key === 'ArrowUp') select(order[index - 1]);
      else if (event.key === 'ArrowDown') select(order[index + 1]);
      else if (event.key === 'Home') select(order[0]);
      else if (event.key === 'End') select(order.at(-1));
      else if (event.key === 'ArrowRight') {
        if (hasChildren && isCollapsed(nodeId)) toggleCollapsed(projectId, nodeId);
        // Its first sub-section shown (a filter may hide some).
        else if (hasChildren && order[index + 1]?.parentId === nodeId) select(order[index + 1]);
      } else if (event.key === 'ArrowLeft') {
        // While filtered every branch is open and stays so: Left goes to the parent.
        if (hasChildren && !isCollapsed(nodeId) && !isFiltering) toggleCollapsed(projectId, nodeId);
        else if (node.parentId) select(displayFlat.find((item) => item.id === node.parentId));
      } else handled = false;
      if (handled) event.preventDefault();
    },
    [
      editor,
      displayFlat,
      isCollapsed,
      isFiltering,
      shownOrder,
      focusRow,
      onSelectNode,
      structural,
      toggleCollapsed,
      projectId,
      textFiltering,
      removeNode,
      onEditBrief,
      editable,
    ],
  );

  const actions: OutlineRowActions = useMemo(
    () => ({
      onSelect: onSelectNode,
      // While filtered every branch is shown open; the saved collapse state is left alone.
      onToggleCollapse: (nodeId) => {
        if (!isFiltering) toggleCollapsed(projectId, nodeId);
      },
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
      onDragStart: (nodeId) => {
        dragHoverRef.current = null;
        setDragId(nodeId);
      },
      onDragOver: (nodeId, position) => {
        const ok =
          dragId !== null &&
          !structuralEditsDisabled &&
          planDrop(dragId, nodeId, position, flat, maxOutlineLevels) !== null;
        // Resting on a collapsed section it could go into opens it (not the dragged row itself,
        // not from the half above it); leaving the row starts the wait again.
        const opensHere =
          dragId !== null &&
          nodeId !== dragId &&
          position !== 'before' &&
          collapsedIds.has(nodeId) &&
          childrenOf(nodeId, flat).length > 0 &&
          planDrop(dragId, nodeId, 'inside', flat, maxOutlineLevels) !== null;
        const now = performance.now();
        if (!opensHere) dragHoverRef.current = null;
        else if (dragHoverRef.current?.nodeId !== nodeId)
          dragHoverRef.current = { nodeId, since: now };
        else if (now - dragHoverRef.current.since >= AUTO_EXPAND_MS) {
          dragHoverRef.current = null;
          expand(projectId, [nodeId]);
        }
        // dragover fires continuously: only a change of target re-renders the rows.
        setDropAtEnd(false);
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
        // A drop on its own place sends nothing (no write, no undo entry).
        if (dragId && placement && !isSamePlace(dragId, placement, flat) && !refuseStructural()) {
          if (placement.parentId) expand(projectId, [placement.parentId]);
          editor.place(dragId, placement);
        }
        endDrag();
      },
      onDragEnd: endDrag,
    }),
    [
      collapsedIds,
      isFiltering,
      endDrag,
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
    const order = shownOrder();
    return order.some((node) => node.id === selectedNodeId)
      ? selectedNodeId
      : (order[0]?.id ?? null);
  }, [shownOrder, selectedNodeId]);

  // Where a drop below the last row puts the dragged row: last among the chapters.
  const endPlacement = useMemo(() => {
    if (dragId === null || structuralEditsDisabled || isFiltering) return null;
    const roots = childrenOf(null, flat);
    const last = roots.at(-1);
    return last ? planDrop(dragId, last.id, 'after', flat, maxOutlineLevels) : null;
  }, [dragId, structuralEditsDisabled, isFiltering, flat, maxOutlineLevels]);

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
        disabledReason: !editable ? notAllowed : editor.canUndo ? undefined : 'Nothing to undo.',
        run: editor.undo,
      },
      {
        id: 'outline.redo',
        title: 'Redo outline edit',
        group: 'Outline',
        disabledReason: !editable ? notAllowed : editor.canRedo ? undefined : 'Nothing to redo.',
        run: editor.redo,
      },
      {
        id: 'outline.addChapter',
        title: 'Add chapter',
        group: 'Outline',
        disabledReason: !editable ? notAllowed : addChapterDisabledReason,
        run: addChapter,
      },
    ],
    [
      editable,
      notAllowed,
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
      {/* One row (#504): the title, the pane's controls and its close button at the far right after
          a thin separator, fitted to the row's width down to the pane's minimum: the title shows
          from 25rem, the controls are 32 px from 21rem, 28 px from 18rem, 24 px below that, and
          below 16rem "Expand all" and "Collapse all" give way (the rows' chevrons and the arrow
          keys still do it). */}
      <PaneToolbar className="@container gap-1 pr-2" data-pane-header="outline">
        <span className="hidden shrink-0 text-xs font-semibold text-foreground @min-[25rem]:inline">
          Outline
        </span>
        <div className="flex min-w-0 flex-1 [scrollbar-width:none] items-center justify-end gap-0.5 overflow-x-auto @min-[19rem]:gap-1">
          {editable && lockedCount > 0 ? (
            <ToolbarIcon
              label="Unlock all"
              tooltip={
                fullRunActive
                  ? CONTENT_UNLOCK_DURING_RUN_MESSAGE
                  : `Unlock all — ${lockedCount} locked`
              }
              disabled={fullRunActive}
              onClick={() => setUnlockAllOpen(true)}
            >
              <LockOpen className="size-3.5" />
            </ToolbarIcon>
          ) : null}
          {editable ? (
            <>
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
            </>
          ) : null}
          {chapterDigests && hasDigestTargets && onOpenGlossary ? (
            <ToolbarIcon label="Glossary" onClick={onOpenGlossary} pressed={glossaryOpen}>
              <BookA className="size-3.5" />
            </ToolbarIcon>
          ) : null}
          {tree.length > 0 ? (
            <>
              <ToolbarIcon
                label="Expand all"
                onClick={() => expandAllAction(projectId)}
                className="@max-[16rem]:hidden"
              >
                <ChevronsUpDown className="size-3.5" />
              </ToolbarIcon>
              <ToolbarIcon
                label="Collapse all"
                onClick={() => collapseAllAction(projectId, nodesWithChildrenIds(flat))}
                className="@max-[16rem]:hidden"
              >
                <ChevronsDownUp className="size-3.5" />
              </ToolbarIcon>
            </>
          ) : null}
          {editable ? (
            <>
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
            </>
          ) : null}
        </div>
        <div aria-hidden="true" className="h-5 w-px shrink-0 bg-border" />
        <ToolbarIcon
          label="Hide outline pane"
          onClick={() => {
            toggleOutline();
            // The pane goes; the focus goes to the rail's button that brings it back.
            requestAnimationFrame(() =>
              document.querySelector<HTMLElement>('[data-pane-rail="left"] button')?.focus(),
            );
          }}
        >
          <PanelLeftClose className="size-3.5" />
        </ToolbarIcon>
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
          {hasIssues ? (
            <Tooltip>
              <TooltipTrigger asChild>
                <Button
                  type="button"
                  variant="outline"
                  size="xs"
                  aria-pressed={issueFilter}
                  data-issue-filter=""
                  className="h-7 shrink-0 gap-2 rounded-full px-2.5 font-semibold tabular-nums aria-pressed:border-primary aria-pressed:bg-primary/10"
                  onClick={() => setOnlyIssues((on) => !on)}
                >
                  {/* Named by its content, so the name holds the counts it shows (issue #385:
                      speech input says what it sees); the words are for assistive tech only. */}
                  <span className="sr-only">Show only sections with open review issues: </span>
                  {issues.major > 0 ? (
                    <span className="flex items-center gap-1">
                      <TriangleAlert
                        aria-hidden="true"
                        className="size-3.5 text-destructive-text"
                      />
                      {issues.major}
                      <span className="sr-only">{issues.minor > 0 ? ' major, ' : ' major'}</span>
                    </span>
                  ) : null}
                  {issues.minor > 0 ? (
                    <span className="flex items-center gap-1">
                      <CircleAlert aria-hidden="true" className="size-3.5 text-warning-text" />
                      {issues.minor}
                      <span className="sr-only"> minor</span>
                    </span>
                  ) : null}
                </Button>
              </TooltipTrigger>
              <TooltipContent>Only sections with open issues</TooltipContent>
            </Tooltip>
          ) : null}
          <ToolbarIcon label="Review overview" onClick={() => openModal('review')}>
            <LayoutGrid className="size-3.5" />
          </ToolbarIcon>
        </div>
      ) : null}

      {structuralEditsDisabled ? (
        <div className="flex items-center gap-2 border-b bg-warning/10 px-3 py-2 text-xs font-medium text-warning-text">
          <Lock className="size-3.5 shrink-0" />
          {STRUCTURE_LOCKED_MESSAGE}
        </div>
      ) : null}

      {editable && (draft.rows || draft.proposal) ? (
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
          onDragOver={(event) => {
            if (dragId === null) return;
            // Near the pane's top or bottom edge a drag scrolls it.
            const box = event.currentTarget.getBoundingClientRect();
            const step = autoScrollStep(event.clientY - box.top, box.height);
            if (step !== 0) event.currentTarget.scrollTop += step;
            // Off the rows (between them, or in the pane's padding) nothing is marked.
            if (!(event.target as HTMLElement).closest('[data-row-line], [data-drop-end]')) {
              setDropTarget(null);
              setDropAtEnd(false);
            }
          }}
          onDragLeave={(event) => {
            if (!event.currentTarget.contains(event.relatedTarget as Node | null)) {
              setDropTarget(null);
              setDropAtEnd(false);
            }
          }}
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
                draggingId={dragId}
                density={density}
                isCollapsed={isCollapsed}
                isGenerating={isGenerating}
                {...(textFiltering ? { highlightQuery: filterQuery.trim() } : {})}
                filtered={isFiltering}
                structuralEditsDisabled={structuralEditsDisabled}
                actions={actions}
                {...(chapterDigests &&
                onOpenDigest &&
                (textChapters.has(entry.node.id) || digestState.has(entry.node.id))
                  ? {
                      digest: {
                        state: digestState.get(entry.node.id) ?? 'none',
                        selected: openDigestId === entry.node.id,
                        onOpen: () => onOpenDigest(entry.node.id),
                      },
                    }
                  : {})}
              />
            ))
          )}
          {dragId !== null && endPlacement ? (
            // Below the last row: the dragged row goes last among the chapters.
            <div
              data-drop-end=""
              className="relative h-10"
              onDragOver={(event) => {
                event.preventDefault();
                event.dataTransfer.dropEffect = 'move';
                setDropTarget(null);
                setDropAtEnd(true);
              }}
              onDrop={(event) => {
                event.preventDefault();
                if (!isSamePlace(dragId, endPlacement, flat) && !refuseStructural())
                  editor.place(dragId, endPlacement);
                endDrag();
              }}
            >
              {dropAtEnd ? (
                <span
                  aria-hidden="true"
                  data-drop-line="end"
                  className="pointer-events-none absolute top-0 right-1 left-4 h-0.5 rounded-full bg-primary"
                />
              ) : null}
            </div>
          ) : null}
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
            <span className={offBudget ? 'font-medium text-warning-text' : undefined} title="Pages">
              {total} / {totalPagesBudget}
            </span>
            {offBudget ? (
              <ToolbarIcon label="Fit to budget" onClick={editor.fitBudget}>
                <Scale className="size-3" />
              </ToolbarIcon>
            ) : null}
          </span>
        ) : null}
        {flat.length > 0 ? (
          <Tooltip>
            <TooltipTrigger asChild>
              <Button
                type="button"
                variant="ghost"
                size="icon-sm"
                aria-label="Dense rows"
                aria-pressed={density === 'dense'}
                className={density === 'dense' ? 'bg-accent text-accent-foreground' : undefined}
                onClick={toggleOutlineDensity}
              >
                <Rows4 className="size-3" />
              </Button>
            </TooltipTrigger>
            <TooltipContent>Dense rows</TooltipContent>
          </Tooltip>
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
