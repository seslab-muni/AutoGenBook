import {
  memo,
  useRef,
  useState,
  type CSSProperties,
  type DragEvent,
  type KeyboardEvent,
  type MouseEvent,
} from 'react';
import {
  ChevronDown,
  ChevronRight,
  CornerDownRight,
  Database,
  FileText,
  GripVertical,
  ListChecks,
  ListPlus,
  ListRestart,
  ListTodo,
  Loader2,
  Lock,
  MoreHorizontal,
  NotebookText,
  Plus,
} from 'lucide-react';
import { toast } from 'sonner';

import { ApiError } from '@/api/client';
import { useUpdateOutlineNodeMutation } from '@/api/queries/outline';
import type { OutlineNode } from '@/api/types';
import { STATUS_LABEL } from '@/lib/node-status';
import {
  ContextMenu,
  ContextMenuContent,
  ContextMenuItem,
  ContextMenuSeparator,
  ContextMenuShortcut,
  ContextMenuTrigger,
} from '@/components/ui/context-menu';
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuShortcut,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu';
import { isShortcutId, shortcutLabel } from '@/features/commands/bindings';
import { useRegisterCommands, type Command } from '@/features/commands/registry';
import { depthLimitMessage, type DropPosition } from '@/features/outline/commands';
import { dropZone } from '@/features/outline/drop-zone';
import { NodeCountBadges } from '@/features/outline/components/node-count-badges';
import { RowStatusBadge, RowStatusDot } from '@/features/outline/components/row-status';
import {
  ADD_UNDER_LOCKED_MESSAGE,
  CONTENT_LOCKED_BADGE_LABEL,
  contentLockDisabledReason,
  contentLockToggleLabel,
} from '@/features/outline/content-lock';
import { useFullRunActive } from '@/features/runs/hooks/use-project-runs';
import { rolledUpIssueCounts, rolledUpStatus, type OutlineTree } from '@/features/outline/model';
import { openRowMenu } from '@/features/outline/row-menu';
import {
  DOT_BELOW,
  HIDE_BELOW,
  rowFit,
  SLOT_NARROW_BELOW,
  statusBadgeWidth,
  stepAtLeast,
} from '@/features/outline/row-fit';
import { inheritedSourceScope, resolveSourceScope } from '@/features/outline/source-scope';
import { notAllowedReason, useProjectAccess } from '@/features/projects/access';
import { cn } from '@/lib/utils';
import { findFolded } from '@/lib/text-match';
import type { OutlineDensity } from '@/stores/ui-store';

/** How a title edit ended: each one is a different next step in the outline pane. */
export type CommitIntent = 'enter' | 'blur' | 'indent' | 'outdent';

export type StructuralCommand = 'up' | 'down' | 'indent' | 'outdent';

export interface OutlineRowActions {
  onSelect: (nodeId: string) => void;
  onToggleCollapse: (nodeId: string) => void;
  onAddChild: (parentId: string) => void;
  onDelete: (nodeId: string) => void;
  onStructural: (nodeId: string, command: StructuralCommand) => void;
  onStartEdit: (nodeId: string) => void;
  onCommitTitle: (nodeId: string, title: string, intent: CommitIntent) => void;
  onCancelEdit: (nodeId: string) => void;
  /** Backspace in an emptied title: the row goes away. */
  onErase: (nodeId: string) => void;
  onUpdate: (nodeId: string, body: { targetPages: number }) => void;
  /** Select the section and open its Chapter options on the brief. */
  onEditBrief: (nodeId: string) => void;
  /** Ask the engine for this node's sections (an outline proposal, issue #185). */
  onPropose: (nodeId: string) => void;
  onDragStart: (nodeId: string) => void;
  onDragOver: (nodeId: string, position: DropPosition) => boolean;
  onDrop: (nodeId: string, position: DropPosition) => void;
  onDragEnd: () => void;
}

interface OutlineRowProps {
  projectId: string;
  entry: OutlineTree;
  flat: readonly OutlineNode[];
  depth: number;
  maxOutlineLevels: number;
  selectedNodeId: string | null;
  /** The one row in the tab order (roving tabindex). */
  tabStopId: string | null;
  /** Position among the rows rendered at this level, and their count (`aria-posinset/setsize`). */
  posInSet: number;
  setSize: number;
  editingId: string | null;
  /** Rows typed but not yet saved (a new row being named): no row actions yet. */
  pendingId: string | null;
  dropTarget: { nodeId: string; position: DropPosition } | null;
  /** The row being dragged, if any: shown lifted out (dimmed) in place, with its sub-sections. */
  draggingId: string | null;
  /** An ancestor is being dragged. */
  inDraggedSubtree?: boolean;
  density: OutlineDensity;
  isCollapsed: (nodeId: string) => boolean;
  /** Whether the active run (if any) is still drafting this node — shows a spinner (issue #21). */
  isGenerating?: (node: OutlineNode) => boolean;
  /** Active filter text: the title renders highlighted and read-only (issue #115). */
  highlightQuery?: string;
  /** The rows show only what matches a filter (the text, or open review issues): no moves. */
  filtered?: boolean;
  /**
   * True while the project has a queued/running run — the backend rejects every structural
   * write (create/delete/move) with 409 then (`OutlineService._reject_if_run_active`, issue #74).
   */
  structuralEditsDisabled: boolean;
  actions: OutlineRowActions;
  /** Issue #449, chapter rows with chapter summaries on: the chapter's summary and key terms. */
  digest?: DigestBadge;
}

export interface DigestBadge {
  /** No digest yet, a run's draft, a person's text, or one drafted from an earlier text. */
  state: 'none' | 'system' | 'person' | 'stale';
  selected: boolean;
  onOpen: () => void;
}

function DigestIcon({ state }: { state: DigestBadge['state'] }) {
  const Icon = DIGEST_ICONS[state];
  return <Icon aria-hidden="true" className="size-3.5" />;
}

const DIGEST_LABELS: Record<DigestBadge['state'], string> = {
  none: 'Summary and key terms: none yet',
  system: 'Summary and key terms: drafted by the system',
  person: 'Summary and key terms: edited',
  stale: 'Summary and key terms: the chapter changed since',
};

const DIGEST_TONES: Record<DigestBadge['state'], string> = {
  none: 'text-muted-foreground',
  system: 'text-muted-foreground',
  person: 'text-primary',
  stale: 'text-amber-700 dark:text-amber-400',
};

// Each state its own shape too, not only its colour.
const DIGEST_ICONS: Record<DigestBadge['state'], typeof ListChecks> = {
  none: ListPlus,
  system: ListChecks,
  person: ListTodo,
  stale: ListRestart,
};

/**
 * Shared with `OutlinePane` so the wording is consistent everywhere the outline's structural
 * edits are disabled for the same reason.
 */
export const STRUCTURE_LOCKED_MESSAGE =
  "A run is active — the outline's structure can't be changed until it finishes or is cancelled.";

/**
 * Hover actions, 24 px targets (WCAG 2.5.8) in both densities: a disabled one stays visible and
 * hoverable, so its title says why.
 */
const ROW_ACTION_CLASS =
  'rounded p-[5px] text-muted-foreground hover:bg-muted hover:text-foreground disabled:cursor-not-allowed disabled:opacity-40 disabled:hover:bg-transparent disabled:hover:text-muted-foreground';

/** A disabled menu item still takes the pointer, so its title (the reason) shows; Radix never selects it. */
const REASON_ITEM_CLASS = 'data-[disabled]:pointer-events-auto data-[disabled]:cursor-not-allowed';

/**
 * What changes with the outline's density (issue #294, #310): normal rows are two lines (56 px: the
 * number and title, then the status, badges, actions and pages), dense rows the compact single
 * line (28 px) whose status and actions swap. The drag handle (24 px wide, the full row height, at
 * the row's indent) and the drop zones are the same in both; only a narrow pane indents dense rows
 * a little more per level than normal ones.
 */
const DENSITY_CLASSES = {
  normal: {
    line: 'h-14 items-start gap-2 py-1',
    // A narrow pane indents 8 px per level here (10 px dense): the roomier row needs the width.
    indent:
      'pl-[calc(var(--row-depth)*16px+24px)] @max-[320px]/outline:pl-[calc(var(--row-depth)*8px+24px)]',
    dropLine:
      'left-[calc(var(--row-depth)*16px+20px)] @max-[320px]/outline:left-[calc(var(--row-depth)*8px+20px)]',
    dropLineChild:
      'left-[calc(var(--row-depth)*16px+36px)] @max-[320px]/outline:left-[calc(var(--row-depth)*8px+28px)]',
    handleLeft:
      'left-[calc(var(--row-depth)*16px)] @max-[320px]/outline:left-[calc(var(--row-depth)*8px)]',
    slot: '',
  },
  dense: {
    line: 'h-7 gap-1.5',
    indent:
      'pl-[calc(var(--row-depth)*16px+24px)] @max-[320px]/outline:pl-[calc(var(--row-depth)*10px+24px)]',
    dropLine:
      'left-[calc(var(--row-depth)*16px+20px)] @max-[320px]/outline:left-[calc(var(--row-depth)*10px+20px)]',
    dropLineChild:
      'left-[calc(var(--row-depth)*16px+36px)] @max-[320px]/outline:left-[calc(var(--row-depth)*10px+30px)]',
    handleLeft:
      'left-[calc(var(--row-depth)*16px)] @max-[320px]/outline:left-[calc(var(--row-depth)*10px)]',
    // The wider face's width (the status badge; the three actions are 76 px).
    slot: 'w-[5.5rem] @max-[300px]/outline:w-[4.75rem]',
  },
} as const;

/** Why the structure cannot change while the outline shows only what matches a filter. */
export const FILTERED_OUTLINE_MESSAGE = 'Not while the outline is filtered.';

/**
 * One entry of a row's menu: the same list backs its context menu, its "More" button and, for the
 * selected row, the commands it registers (the palette's). `key` is the command's id: its shortcut,
 * if it has one, is the one in `BINDINGS`.
 */
type RowMenuItem = {
  kind: 'item';
  key: string;
  label: string;
  disabled?: boolean;
  /** Why it is disabled: the item's title, and it stays hoverable so the title shows. */
  reason?: string | undefined;
  destructive?: boolean;
  onSelect: () => void;
  /** What the command runs, where that is not what the menu item does. */
  run?: () => void;
};
type RowMenuEntry = { kind: 'separator'; key: string } | RowMenuItem;

const NO_COMMANDS: readonly Command[] = [];

function entryShortcut(key: string): string | undefined {
  return isShortcutId(key) ? shortcutLabel(key) : undefined;
}

function ContextMenuEntries({ entries }: { entries: readonly RowMenuEntry[] }) {
  return entries.map((entry) =>
    entry.kind === 'separator' ? (
      <ContextMenuSeparator key={entry.key} />
    ) : (
      <ContextMenuItem
        key={entry.key}
        disabled={entry.disabled}
        title={entry.disabled ? entry.reason : undefined}
        className={entry.disabled && entry.reason ? REASON_ITEM_CLASS : undefined}
        {...(entry.destructive ? { variant: 'destructive' as const } : {})}
        onSelect={entry.onSelect}
      >
        {entry.label}
        {entryShortcut(entry.key) ? (
          <ContextMenuShortcut>{entryShortcut(entry.key)}</ContextMenuShortcut>
        ) : null}
      </ContextMenuItem>
    ),
  );
}

function DropdownMenuEntries({ entries }: { entries: readonly RowMenuEntry[] }) {
  return entries.map((entry) =>
    entry.kind === 'separator' ? (
      <DropdownMenuSeparator key={entry.key} />
    ) : (
      <DropdownMenuItem
        key={entry.key}
        disabled={entry.disabled}
        title={entry.disabled ? entry.reason : undefined}
        className={entry.disabled && entry.reason ? REASON_ITEM_CLASS : undefined}
        {...(entry.destructive ? { variant: 'destructive' as const } : {})}
        onSelect={entry.onSelect}
      >
        {entry.label}
        {entryShortcut(entry.key) ? (
          <DropdownMenuShortcut>{entryShortcut(entry.key)}</DropdownMenuShortcut>
        ) : null}
      </DropdownMenuItem>
    ),
  );
}

function reportError(error: unknown, fallback: string) {
  const problem = error instanceof ApiError ? error.problem : undefined;
  toast.error(problem?.detail ?? problem?.title ?? fallback);
}

function formatPages(pages: number): string {
  return Number.isInteger(pages) ? String(pages) : pages.toFixed(1);
}

/**
 * Wraps the first case- and accent-insensitive match of `query` in `text` with `<mark>`, or returns
 * `text` unchanged if there's no match (`findFolded` maps the match back to `text`'s own indices).
 */
function highlightMatch(text: string, query: string): React.ReactNode {
  const match = findFolded(text, query);
  if (!match) return text;
  const [start, end] = match;
  return (
    <>
      {text.slice(0, start)}
      <mark className="rounded-sm bg-primary/25 text-inherit">{text.slice(start, end)}</mark>
      {text.slice(end)}
    </>
  );
}

/**
 * The compact source-scope marker after a row's title (issue #138): a solid pill for the node's
 * own selection, a dashed one for a selection it inherits, "All" for an explicit all-sources
 * override under a scoped ancestor, and nothing when retrieval is unrestricted.
 */
function SourceScopePill({
  node,
  flat,
  className,
}: {
  node: OutlineNode;
  flat: readonly OutlineNode[];
  className?: string;
}) {
  const sectionOf = (nodeId: string | null) =>
    flat.find((item) => item.id === nodeId)?.sectionNumber ?? '';
  let variant: 'own' | 'inherited' | 'all';
  let count = 0;
  let label: string;
  if (node.sourceScope === 'selected' && node.sourceIds.length > 0) {
    variant = 'own';
    count = node.sourceIds.length;
    label = `${count} ${count === 1 ? 'source' : 'sources'} selected on this node`;
  } else if (node.sourceScope === 'inherit') {
    const effective = resolveSourceScope(node.id, flat);
    if (effective.kind !== 'selected') return null;
    variant = 'inherited';
    count = effective.sourceIds.length;
    label = `${count} ${count === 1 ? 'source' : 'sources'} inherited from §${sectionOf(effective.fromNodeId)}`;
  } else if (node.sourceScope === 'all') {
    const inherited = inheritedSourceScope(node.id, flat);
    if (inherited.kind !== 'selected') return null;
    variant = 'all';
    label = `Uses all project sources instead of §${sectionOf(inherited.fromNodeId)}'s selection`;
  } else {
    return null;
  }

  return (
    <span
      title={label}
      data-scope-pill={variant}
      className={cn(
        'inline-flex h-4 shrink-0 items-center gap-0.5 rounded-full border px-1.5 font-mono text-[10px] leading-none font-semibold',
        className,
        variant === 'own' && 'border-primary/30 bg-primary/10 text-primary',
        variant === 'inherited' && 'border-dashed border-muted-foreground/40 text-muted-foreground',
        variant === 'all' && 'border-border text-muted-foreground',
      )}
    >
      <span className="sr-only">{label}</span>
      <span aria-hidden="true" className="inline-flex items-center gap-0.5">
        {variant === 'own' ? <Database className="size-2.5" /> : null}
        {variant === 'inherited' ? <CornerDownRight className="size-2.5" /> : null}
        {variant === 'all' ? 'All' : count}
      </span>
    </span>
  );
}

/** The title being named: Enter, Tab, Shift+Tab, Escape and Backspace drive the outline pane. */
function TitleInput({
  node,
  placeholder,
  actions,
}: {
  node: OutlineNode;
  placeholder: string | undefined;
  actions: OutlineRowActions;
}) {
  const doneRef = useRef(false);
  function finish(event: KeyboardEvent<HTMLInputElement>, intent: CommitIntent) {
    event.preventDefault();
    event.stopPropagation();
    doneRef.current = true;
    actions.onCommitTitle(node.id, event.currentTarget.value, intent);
  }
  return (
    <input
      autoFocus
      aria-label="Title"
      defaultValue={node.title}
      placeholder={placeholder}
      className="h-5 min-w-0 flex-1 rounded-sm border border-input bg-background px-1 py-0 text-sm outline-none placeholder:text-muted-foreground focus:border-ring focus:ring-[3px] focus:ring-ring/50"
      onClick={(event) => event.stopPropagation()}
      onFocus={() => {
        doneRef.current = false;
      }}
      onKeyDown={(event) => {
        if (event.key === 'Enter') finish(event, 'enter');
        else if (event.key === 'Tab') finish(event, event.shiftKey ? 'outdent' : 'indent');
        else if (event.key === 'Escape') {
          event.preventDefault();
          event.stopPropagation();
          doneRef.current = true;
          actions.onCancelEdit(node.id);
        } else if (event.key === 'Backspace' && event.currentTarget.value === '') {
          event.preventDefault();
          event.stopPropagation();
          doneRef.current = true;
          actions.onErase(node.id);
        } else {
          event.stopPropagation();
        }
      }}
      onBlur={(event) => {
        if (!doneRef.current) actions.onCommitTitle(node.id, event.currentTarget.value, 'blur');
      }}
    />
  );
}

/** A page budget typed in place; saved on Enter or blur. */
function PagesInput({
  node,
  tabbable,
  actions,
  className,
}: {
  node: OutlineNode;
  tabbable: boolean;
  actions: OutlineRowActions;
  className?: string;
}) {
  const [draft, setDraft] = useState(formatPages(node.targetPages));
  const [editing, setEditing] = useState(false);
  // A refetch may change the budget; it never replaces what is being typed.
  const shown = editing ? draft : formatPages(node.targetPages);
  function commit() {
    setEditing(false);
    const pages = Math.round(Number(draft) * 10) / 10;
    if (Number.isFinite(pages) && pages > 0 && pages <= 2000 && pages !== node.targetPages) {
      actions.onUpdate(node.id, { targetPages: pages });
    }
  }
  return (
    <input
      type="number"
      inputMode="decimal"
      min={0.1}
      max={2000}
      step={0.5}
      aria-label="Pages"
      title="Pages"
      tabIndex={tabbable ? 0 : -1}
      value={shown}
      className={cn(
        'h-6 w-11 shrink-0 [appearance:textfield] rounded-sm bg-transparent px-0.5 text-right font-mono text-[11px] text-foreground/70 tabular-nums outline-none hover:bg-muted focus:bg-background focus:text-foreground focus-visible:ring-[2px] focus-visible:ring-ring/50 [&::-webkit-inner-spin-button]:appearance-none',
        className,
      )}
      onClick={(event) => event.stopPropagation()}
      onFocus={() => {
        setDraft(formatPages(node.targetPages));
        setEditing(true);
      }}
      onChange={(event) => setDraft(event.target.value)}
      onKeyDown={(event) => {
        event.stopPropagation();
        if (event.key === 'Enter') event.currentTarget.blur();
        if (event.key === 'Escape') {
          setDraft(formatPages(node.targetPages));
          setEditing(false);
          event.currentTarget.blur();
        }
      }}
      onBlur={() => {
        if (editing) commit();
      }}
    />
  );
}

/** The drop zone under the pointer on a row's line (`drop-zone.ts`). */
function dropPosition(event: DragEvent<HTMLElement>, open: boolean): DropPosition {
  const line = event.currentTarget;
  const box = line.getBoundingClientRect();
  return dropZone({
    x: event.clientX - box.left,
    y: event.clientY - box.top,
    height: box.height,
    iconStart: parseFloat(getComputedStyle(line).paddingLeft) || 0,
    open,
  });
}

function OutlineRowComponent({
  projectId,
  entry,
  flat,
  depth,
  maxOutlineLevels,
  selectedNodeId,
  tabStopId,
  posInSet,
  setSize,
  editingId,
  pendingId,
  dropTarget,
  draggingId,
  inDraggedSubtree = false,
  density,
  isCollapsed,
  isGenerating,
  highlightQuery,
  filtered = false,
  structuralEditsDisabled,
  actions,
  digest,
}: OutlineRowProps) {
  const { node, children } = entry;
  const hasChildren = children.length > 0;
  const collapsed = isCollapsed(node.id);
  const isSelected = selectedNodeId === node.id;
  const isEditing = editingId === node.id;
  const isPending = pendingId === node.id;
  const generating = isGenerating?.(node) ?? false;
  const rowRef = useRef<HTMLDivElement>(null);
  /** Edit brief was chosen in the context menu: its close must not take focus back. */
  const briefRequestedRef = useRef(false);
  const isTabStop = tabStopId === node.id;
  const updateMutation = useUpdateOutlineNodeMutation(projectId, node.id);
  const drop = dropTarget?.nodeId === node.id ? dropTarget.position : null;
  const isDragging = draggingId === node.id;
  const dimmed = isDragging || inDraggedSubtree;
  // Issue #341: a reviewer or reader sees the outline as it is - no menus, moves or edits.
  const { can, role } = useProjectAccess();
  const editable = can.edit;
  const movable = editable && !structuralEditsDisabled && !filtered && !isPending;

  // Content lock (issue #113) - against `flat`, not `entry.children`: an active filter prunes
  // children out of the visible tree, and a parent must never look lockable because of that.
  const contentLockDisabledMessage = contentLockDisabledReason(
    node,
    flat,
    useFullRunActive(projectId),
  );
  const contentLockLabel = contentLockToggleLabel(node);
  // Adding (or proposing) sub-sections is always offered, disabled with the reason where the API
  // would refuse it: during a run, at the project's depth limit (`level` is 1-based, as the API
  // counts it), or under a content-locked leaf.
  const addChildDisabledMessage = structuralEditsDisabled
    ? STRUCTURE_LOCKED_MESSAGE
    : node.level >= maxOutlineLevels
      ? depthLimitMessage(maxOutlineLevels)
      : node.contentLocked
        ? ADD_UNDER_LOCKED_MESSAGE
        : undefined;

  function toggleContentLock() {
    updateMutation.mutate(
      { contentLocked: !node.contentLocked },
      { onError: (error) => reportError(error, 'Could not change the content lock') },
    );
  }

  const [moreOpen, setMoreOpen] = useState(false);
  // What gives way first when this row's line is short (issue #259), from what the row holds.
  const sizes = DENSITY_CLASSES[density];
  const twoLine = density === 'normal';
  const status = rolledUpStatus(node, flat);
  const issues = rolledUpIssueCounts(node, flat);
  const issueCount = issues.major > 0 ? issues.major : issues.minor;
  const fit = rowFit(
    {
      statusWidth:
        issueCount > 0
          ? statusBadgeWidth(`${issueCount} ${issues.major > 0 ? 'major' : 'minor'}`, true)
          : statusBadgeWidth(STATUS_LABEL[status]),
      sectionNumber: node.sectionNumber,
      contentLocked: node.contentLocked,
      countBadges:
        Number((node.openCommentCount ?? 0) > 0) + Number((node.pendingSuggestionCount ?? 0) > 0),
      hasScopePill:
        node.sourceScope === 'all' || resolveSourceScope(node.id, flat).kind === 'selected',
    },
    density,
  );
  const pagesStep = stepAtLeast(fit.pagesBelow);
  const yieldsPages = HIDE_BELOW[pagesStep];
  const showsWhenPagesYield = DOT_BELOW[pagesStep];
  // "1.2.3" -> "…3"; nothing to shorten on a chapter or a section.
  const numberParts = node.sectionNumber.split('.');
  const shortNumber = numberParts.length > 2 ? `…${numberParts.at(-1)}` : null;
  const dotStep = stepAtLeast(fit.dotBelow);
  // The actions show while the row is hovered (or its "More" menu is open): in place of the
  // status on a dense row, beside it on a normal one. None on a row being typed or being dragged.
  const showActions = editable && !isEditing && !isPending && !dimmed;

  const menu: RowMenuEntry[] = [
    {
      kind: 'item',
      key: 'outline.addChild',
      label: 'Add sub-section',
      disabled: Boolean(addChildDisabledMessage),
      reason: addChildDisabledMessage,
      onSelect: () => actions.onAddChild(node.id),
    },
    {
      kind: 'item',
      key: 'outline.propose',
      label: 'Propose sections',
      disabled: Boolean(addChildDisabledMessage),
      reason: addChildDisabledMessage,
      onSelect: () => actions.onPropose(node.id),
    },
    {
      kind: 'item',
      key: 'outline.rename',
      label: 'Rename',
      disabled: Boolean(highlightQuery),
      reason: highlightQuery ? FILTERED_OUTLINE_MESSAGE : undefined,
      onSelect: () => actions.onStartEdit(node.id),
    },
    {
      kind: 'item',
      key: 'outline.brief',
      label: 'Edit brief',
      onSelect: () => {
        briefRequestedRef.current = true;
        actions.onEditBrief(node.id);
      },
      // No menu closes after it: nothing to keep the focus from.
      run: () => actions.onEditBrief(node.id),
    },
    {
      kind: 'item',
      key: 'outline.lock',
      label: contentLockLabel,
      disabled: Boolean(contentLockDisabledMessage),
      reason: contentLockDisabledMessage,
      onSelect: toggleContentLock,
    },
    { kind: 'separator', key: 'moves' },
    ...(
      [
        ['up', 'Move up', 'outline.moveUp'],
        ['down', 'Move down', 'outline.moveDown'],
        ['outdent', 'Outdent', 'outline.outdent'],
        ['indent', 'Indent', 'outline.indent'],
      ] as const
    ).map(([command, label, id]): RowMenuEntry => ({
      kind: 'item',
      key: id,
      label,
      disabled: !movable,
      reason: structuralEditsDisabled
        ? STRUCTURE_LOCKED_MESSAGE
        : filtered
          ? FILTERED_OUTLINE_MESSAGE
          : undefined,
      onSelect: () => actions.onStructural(node.id, command),
    })),
    { kind: 'separator', key: 'delete' },
    {
      kind: 'item',
      key: 'outline.delete',
      label: 'Delete',
      destructive: true,
      disabled: structuralEditsDisabled,
      reason: structuralEditsDisabled ? STRUCTURE_LOCKED_MESSAGE : undefined,
      onSelect: () => actions.onDelete(node.id),
    },
  ];

  // The selected row's actions are also commands (the palette lists them): the same list as its
  // menus, so a command is offered, refused and named the same way in all three.
  // A role that may not edit (issue #341) gets no menus, but the palette still lists the row's
  // commands, each refused with the reason.
  const commandEntries: RowMenuEntry[] = editable
    ? menu
    : // As below: the entries' handlers touch the brief ref only when they run.
      // eslint-disable-next-line react-hooks/refs
      menu.map((entry) =>
        entry.kind === 'item'
          ? { ...entry, disabled: true, reason: notAllowedReason(role) }
          : entry,
      );
  const commands: readonly Command[] =
    isSelected && !isEditing && !isPending
      ? // The entries' handlers touch the brief ref only when they run, never while rendering.
        // eslint-disable-next-line react-hooks/refs
        commandEntries
          .filter((entry): entry is RowMenuItem => entry.kind === 'item')
          .map((entry) => ({
            id: entry.key,
            title: entry.label,
            group: 'Outline',
            disabledReason: entry.disabled ? (entry.reason ?? entry.label) : undefined,
            run: entry.run ?? entry.onSelect,
          }))
      : NO_COMMANDS;
  useRegisterCommands(commands);

  /**
   * Shared by both menus. Edit brief opens Chapter options, which takes focus itself: handing it back
   * to this row would close the popover again (focus outside). Rename and Add sub-section open a
   * title field: focus goes there, not back to this row.
   */
  function onMenuCloseAutoFocus(event: Event) {
    if (briefRequestedRef.current) {
      briefRequestedRef.current = false;
      event.preventDefault();
      return;
    }
    event.preventDefault();
    const title = rowRef.current
      ?.closest('[role="tree"]')
      ?.querySelector<HTMLInputElement>('input[aria-label="Title"]');
    // Rename and Add sub-section open a title field: focus goes there. Otherwise back to the tree's
    // focusable row (the selected one) - not this row, which a menu does not select, so the tree's
    // keys (Delete) never act on a row that is not selected - and not to the "More" button: it is
    // out of the tab order and goes away with the pointer.
    if (title) title.focus();
    else
      rowRef.current
        ?.closest('[role="tree"]')
        ?.querySelector<HTMLElement>('[role="treeitem"][tabindex="0"]')
        ?.focus();
  }

  /** A right-click inside an open menu must not open the row's context menu on top of it. */
  function keepMenuContextMenu(event: MouseEvent<HTMLElement>) {
    event.preventDefault();
    event.stopPropagation();
  }

  // Dense rows show the actions instead of the status, never on top of it: the hidden face is
  // `display: none` - neither hit-tested, nor read, nor showing a tooltip. Normal rows have room for
  // both, the actions in a place of their own. Only the pointer shows the actions: a keyboard user
  // on the row keeps hearing and seeing its status, and reaches the actions through its menu
  // (Shift+F10). A finger cannot hover: where one may be the input, the selected row (the one
  // tapped) shows them, as it shows its drag handle; a dense row's status then gives way on screen
  // only - still read, as the selected row is the one the keyboard and a screen reader are on.
  const touchShown = isSelected && showActions;
  const actionsShown = moreOpen
    ? 'flex'
    : cn('hidden group-hover:flex', touchShown && 'any-pointer-coarse:flex');
  const statusShown =
    moreOpen && !twoLine
      ? 'hidden'
      : showActions && !twoLine
        ? cn('flex group-hover:hidden', touchShown && 'any-pointer-coarse:sr-only')
        : 'flex';

  const expander = hasChildren ? (
    <button
      type="button"
      tabIndex={-1}
      aria-label={collapsed ? 'Expand' : 'Collapse'}
      // A 24 px target in a 16 px column: the margins give the extra back on the right, into the
      // gap, so the box never reaches under the drag handle on its left.
      className="-my-1 -mr-2 flex size-6 shrink-0 items-center justify-center rounded text-muted-foreground hover:text-foreground"
      onClick={(event) => {
        event.stopPropagation();
        actions.onToggleCollapse(node.id);
      }}
    >
      {collapsed ? <ChevronRight className="size-3.5" /> : <ChevronDown className="size-3.5" />}
    </button>
  ) : (
    <FileText aria-hidden="true" className="size-3.5 shrink-0 text-muted-foreground" />
  );

  // Where the line is short, a deep number shows its own last part ("…5"): the indent already says
  // where it sits, and a cut "1.1." would read as another number.
  const sectionNumber = (
    <>
      <span
        className={cn(
          // Still the last thing to give way (after the title's minimum) on the deepest rows.
          'min-w-0 truncate font-mono text-[11px] font-semibold text-foreground/70',
          shortNumber && yieldsPages,
        )}
      >
        {highlightQuery ? highlightMatch(node.sectionNumber, highlightQuery) : node.sectionNumber}
      </span>
      {shortNumber ? (
        <span
          className={cn(
            'hidden shrink-0 font-mono text-[11px] font-semibold text-foreground/70',
            showsWhenPagesYield,
          )}
        >
          <span aria-hidden="true">{shortNumber}</span>
          <span className="sr-only">{node.sectionNumber}</span>
        </span>
      ) : null}
    </>
  );

  const title = isEditing ? (
    <TitleInput
      node={node}
      placeholder={isPending ? (node.parentId ? 'New sub-section' : 'New chapter') : undefined}
      actions={actions}
    />
  ) : (
    <span
      title={`${node.sectionNumber} ${node.title}`}
      className={cn('min-w-8 flex-1 truncate text-sm', twoLine && hasChildren && 'font-medium')}
    >
      {highlightQuery ? highlightMatch(node.title, highlightQuery) : node.title}
    </span>
  );

  const badges = (
    <>
      {digest ? (
        <button
          type="button"
          tabIndex={-1}
          title={DIGEST_LABELS[digest.state]}
          aria-label={DIGEST_LABELS[digest.state]}
          aria-current={digest.selected || undefined}
          data-digest-badge={digest.state}
          className={cn(
            'inline-flex size-5 shrink-0 items-center justify-center rounded-sm hover:bg-muted',
            DIGEST_TONES[digest.state],
            digest.selected && 'bg-muted',
          )}
          onClick={(event) => {
            event.stopPropagation();
            digest.onOpen();
          }}
          onDoubleClick={(event) => event.stopPropagation()}
        >
          <DigestIcon state={digest.state} />
        </button>
      ) : null}
      <SourceScopePill node={node} flat={flat} className={yieldsPages} />
      <NodeCountBadges node={node} />
      {node.contentLocked ? (
        <span
          title={CONTENT_LOCKED_BADGE_LABEL}
          data-content-locked=""
          className="inline-flex h-4 shrink-0 items-center rounded-full border border-primary/30 bg-primary/10 px-1.5 text-primary"
        >
          <span className="sr-only">{CONTENT_LOCKED_BADGE_LABEL}</span>
          <Lock aria-hidden="true" className="size-2.5" />
        </span>
      ) : null}
    </>
  );

  const pages = isEditing ? null : editable ? (
    <PagesInput node={node} tabbable={isTabStop} actions={actions} className={yieldsPages} />
  ) : (
    <span
      title="Pages"
      className={cn(
        'h-6 w-11 shrink-0 px-0.5 text-right font-mono text-[11px] leading-6 text-foreground/70 tabular-nums',
        yieldsPages,
      )}
    >
      {formatPages(node.targetPages)}
      <span className="sr-only"> pages</span>
    </span>
  );

  // While a run drafts it, the spinner stands in for the status (there is room for one of them).
  const statusFaces = generating ? (
    <Loader2
      role="img"
      className="mx-1 size-3 shrink-0 animate-spin text-primary"
      aria-label="Generating"
    />
  ) : (
    <>
      <RowStatusBadge
        status={status}
        issues={issues}
        className={cn('@max-[300px]/outline:hidden', HIDE_BELOW[dotStep])}
      />
      <RowStatusDot
        status={status}
        issues={issues}
        className={cn('mx-1 hidden @max-[300px]/outline:inline-block', DOT_BELOW[dotStep])}
      />
    </>
  );

  const rowActions = showActions ? (
    <div
      data-row-actions=""
      className={cn('items-center gap-0.5', actionsShown)}
      onDoubleClick={(event) => event.stopPropagation()}
    >
      <button
        type="button"
        tabIndex={-1}
        title={addChildDisabledMessage ?? 'Add sub-section'}
        aria-label="Add sub-section"
        disabled={Boolean(addChildDisabledMessage)}
        className={ROW_ACTION_CLASS}
        onClick={(event) => {
          event.stopPropagation();
          actions.onAddChild(node.id);
        }}
      >
        <Plus className="size-3.5" />
      </button>
      <button
        type="button"
        tabIndex={-1}
        title="Brief"
        aria-label="Brief"
        className={ROW_ACTION_CLASS}
        onClick={(event) => {
          event.stopPropagation();
          actions.onEditBrief(node.id);
        }}
      >
        <NotebookText className="size-3.5" />
      </button>
      <DropdownMenu open={moreOpen} onOpenChange={setMoreOpen}>
        <DropdownMenuTrigger asChild>
          <button
            type="button"
            tabIndex={-1}
            title="More"
            aria-label="More"
            className={ROW_ACTION_CLASS}
            onClick={(event) => event.stopPropagation()}
          >
            <MoreHorizontal className="size-3.5" />
          </button>
        </DropdownMenuTrigger>
        <DropdownMenuContent
          align="end"
          onCloseAutoFocus={onMenuCloseAutoFocus}
          onContextMenu={keepMenuContextMenu}
        >
          <DropdownMenuEntries entries={menu} />
        </DropdownMenuContent>
      </DropdownMenu>
    </div>
  ) : null;

  // A flat tree (`aria-level`, `aria-setsize`, `aria-posinset`): each treeitem holds only its own
  // line - named by its content, so its name is what it shows (label in name) - and its
  // sub-sections follow it.
  return (
    <>
      <div
        ref={rowRef}
        role="treeitem"
        aria-selected={isSelected}
        aria-level={depth + 1}
        aria-setsize={setSize}
        aria-posinset={posInSet}
        {...(hasChildren ? { 'aria-expanded': !collapsed } : {})}
        tabIndex={isTabStop ? 0 : -1}
        data-node-id={node.id}
        className="group relative rounded-md outline-none [&:focus-visible>[data-row-line]]:ring-[2px] [&:focus-visible>[data-row-line]]:ring-ring/50"
        onContextMenu={(event) => {
          // A `contextmenu` on the focused row itself (a browser's own Shift+F10 / menu key) goes
          // on to the line the menu is attached to.
          if (event.target !== event.currentTarget) return;
          event.preventDefault();
          if (editable) openRowMenu(event.currentTarget);
        }}
        onClick={(event) => {
          // React bubbles a click in a portalled menu up to here: a menu item does its own thing
          // (Edit brief selects the row with the brief request, which this would drop).
          if (event.currentTarget.contains(event.target as Node)) actions.onSelect(node.id);
        }}
      >
        <ContextMenu>
          <ContextMenuTrigger asChild disabled={!editable}>
            {/* Its own size container: what yields when the line is narrow (status to a dot, then
                the page budget) follows the width left after the indent, so deep rows yield first. */}
            <div
              data-row-line=""
              data-drop={drop ?? undefined}
              className={cn(
                '@container relative flex items-center rounded-md pr-1.5 text-sm',
                // The first 24 px are the drag handle's (at the row's indent, before its icon).
                sizes.line,
                sizes.indent,
                isSelected ? 'bg-accent text-accent-foreground' : 'hover:bg-accent/50',
                drop === 'inside' && 'bg-primary/10 ring-2 ring-primary ring-inset',
                dimmed && 'opacity-40',
              )}
              style={{ '--row-depth': depth } as CSSProperties}
              onDoubleClick={() => {
                if (editable && !highlightQuery) actions.onStartEdit(node.id);
              }}
              onDragOver={(event) => {
                if (actions.onDragOver(node.id, dropPosition(event, hasChildren && !collapsed))) {
                  event.preventDefault();
                  event.dataTransfer.dropEffect = 'move';
                } else {
                  // Not here (depth limit, into itself, during a run): the not-allowed cursor.
                  event.dataTransfer.dropEffect = 'none';
                }
              }}
              onDrop={(event) => {
                event.preventDefault();
                actions.onDrop(node.id, dropPosition(event, hasChildren && !collapsed));
              }}
            >
              {drop === 'before' || drop === 'after' || drop === 'first' ? (
                // Where the row lands: a line at the depth it lands at, above or below this row
                // (below it one level in for its first sub-section).
                <span
                  aria-hidden="true"
                  data-drop-line={drop}
                  className={cn(
                    'pointer-events-none absolute right-1 z-10 h-0.5 rounded-full bg-primary',
                    drop === 'first' ? sizes.dropLineChild : sizes.dropLine,
                    "before:absolute before:top-1/2 before:-left-1.5 before:size-2 before:-translate-y-1/2 before:rounded-full before:border-2 before:border-primary before:bg-background before:content-['']",
                    drop === 'before' ? '-top-px' : '-bottom-px',
                  )}
                />
              ) : null}
              {movable && !isEditing ? (
                // The drag source: the full row height, 24 px wide, at the row's indent. Only it
                // starts a drag, so where the pointer is says where the row goes (as a child to the
                // right), and clicks, double-clicks and the page budget never start one. The drag
                // image is the whole row.
                <span
                  aria-hidden="true"
                  data-drag-handle=""
                  draggable
                  className={cn(
                    'absolute inset-y-0 flex w-6 cursor-grab items-center justify-center rounded-l-md text-muted-foreground active:cursor-grabbing',
                    sizes.handleLeft,
                    'invisible group-hover:visible hover:text-foreground',
                    (isSelected || isDragging) && 'visible',
                  )}
                  onClick={(event) => event.stopPropagation()}
                  onDoubleClick={(event) => event.stopPropagation()}
                  onDragStart={(event) => {
                    event.dataTransfer.effectAllowed = 'move';
                    event.dataTransfer.setData('text/plain', node.title);
                    const line = event.currentTarget.parentElement;
                    if (line) {
                      const box = line.getBoundingClientRect();
                      event.dataTransfer.setDragImage(
                        line,
                        event.clientX - box.left,
                        event.clientY - box.top,
                      );
                    }
                    // After the browser has taken the drag image: the row dims only then.
                    setTimeout(() => actions.onDragStart(node.id), 0);
                  }}
                  onDragEnd={() => actions.onDragEnd()}
                >
                  <GripVertical className="size-4" />
                </span>
              ) : null}
              {twoLine ? (
                <>
                  {/* The icon goes with the first line; the second starts under the title. */}
                  <span className="flex h-6 shrink-0 items-center">{expander}</span>
                  <div className="flex min-w-0 flex-1 flex-col gap-0.5">
                    <div className="flex h-6 min-w-0 items-center gap-2">
                      {sectionNumber}
                      {title}
                    </div>
                    <div className="flex h-6 min-w-0 items-center gap-1.5">
                      {isPending ? null : (
                        <>
                          <span data-row-status="" className="flex items-center gap-1">
                            {statusFaces}
                          </span>
                          {badges}
                          {/* The actions have a place of their own: nothing swaps out. */}
                          <span className="flex-1" />
                          {rowActions}
                          {pages}
                        </>
                      )}
                    </div>
                  </div>
                </>
              ) : (
                <>
                  {expander}
                  {sectionNumber}
                  {title}
                  {isPending ? null : (
                    <>
                      {badges}
                      {pages}
                      {/* One slot, two faces: the status at rest, the actions on hover. A fixed
                          width, the wider face's, right-aligned: nothing moves when the faces swap,
                          and the page budgets line up. Narrower where the status is a dot. */}
                      <div
                        data-row-slot=""
                        className={cn(
                          'flex shrink-0 items-center justify-end',
                          sizes.slot,
                          SLOT_NARROW_BELOW[dotStep],
                        )}
                      >
                        <span data-row-status="" className={cn('items-center gap-1', statusShown)}>
                          {statusFaces}
                        </span>
                        {rowActions}
                      </div>
                    </>
                  )}
                </>
              )}
            </div>
          </ContextMenuTrigger>
          <ContextMenuContent
            onCloseAutoFocus={onMenuCloseAutoFocus}
            onContextMenu={keepMenuContextMenu}
          >
            <ContextMenuEntries entries={menu} />
          </ContextMenuContent>
        </ContextMenu>
      </div>
      {hasChildren && !collapsed ? (
        <>
          {children.map((child, index) => (
            <OutlineRow
              key={child.node.id}
              posInSet={index + 1}
              setSize={children.length}
              projectId={projectId}
              entry={child}
              flat={flat}
              depth={depth + 1}
              maxOutlineLevels={maxOutlineLevels}
              selectedNodeId={selectedNodeId}
              tabStopId={tabStopId}
              editingId={editingId}
              pendingId={pendingId}
              dropTarget={dropTarget}
              draggingId={draggingId}
              inDraggedSubtree={dimmed}
              density={density}
              isCollapsed={isCollapsed}
              {...(isGenerating ? { isGenerating } : {})}
              {...(highlightQuery ? { highlightQuery } : {})}
              filtered={filtered}
              structuralEditsDisabled={structuralEditsDisabled}
              actions={actions}
            />
          ))}
        </>
      ) : null}
    </>
  );
}

/** Memoized — a tree of up to hundreds of rows shouldn't re-render wholesale on every pane-level state change. */
export const OutlineRow = memo(OutlineRowComponent);
