import { memo, useRef, useState, type DragEvent, type KeyboardEvent } from 'react';
import {
  ChevronDown,
  ChevronRight,
  CornerDownRight,
  Database,
  FileText,
  GripVertical,
  Loader2,
  Lock,
  LockOpen,
  NotebookText,
  Plus,
  Sparkles,
  Trash2,
} from 'lucide-react';
import { toast } from 'sonner';

import { ApiError } from '@/api/client';
import { useUpdateOutlineNodeMutation } from '@/api/queries/outline';
import type { OutlineNode } from '@/api/types';
import { StatusBadge } from '@/components/status-badge';
import {
  ContextMenu,
  ContextMenuContent,
  ContextMenuItem,
  ContextMenuSeparator,
  ContextMenuShortcut,
  ContextMenuTrigger,
} from '@/components/ui/context-menu';
import type { DropPosition } from '@/features/outline/commands';
import { NodeCountBadges } from '@/features/outline/components/node-count-badges';
import {
  ADD_UNDER_LOCKED_MESSAGE,
  CONTENT_LOCKED_BADGE_LABEL,
  contentLockDisabledReason,
  contentLockToggleLabel,
} from '@/features/outline/content-lock';
import { rolledUpStatus, type OutlineTree } from '@/features/outline/model';
import { inheritedSourceScope, resolveSourceScope } from '@/features/outline/source-scope';
import { cn } from '@/lib/utils';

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
  onUpdate: (nodeId: string, body: { summary?: string; targetPages?: number }) => void;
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
  isCollapsed: (nodeId: string) => boolean;
  /** Whether the active run (if any) is still drafting this node — shows a spinner (issue #21). */
  isGenerating?: (node: OutlineNode) => boolean;
  /** Active filter text: the title renders highlighted and read-only (issue #115). */
  highlightQuery?: string;
  /**
   * True while the project has a queued/running run — the backend rejects every structural
   * write (create/delete/move) with 409 then (`OutlineService._reject_if_run_active`, issue #74).
   */
  structuralEditsDisabled: boolean;
  actions: OutlineRowActions;
}

/**
 * Shared with `OutlinePane` so the wording is consistent everywhere the outline's structural
 * edits are disabled for the same reason.
 */
export const STRUCTURE_LOCKED_MESSAGE =
  "A run is active — the outline's structure can't be changed until it finishes or is cancelled.";

/** Why a row at the project's deepest allowed level takes no sub-sections. */
export function depthLimitMessage(maxOutlineLevels: number): string {
  return `Outline depth is ${maxOutlineLevels} ${maxOutlineLevels === 1 ? 'level' : 'levels'} (project settings)`;
}

/** Hover actions: a disabled one stays visible and hoverable, so its title says why. */
const ROW_ACTION_CLASS =
  'rounded p-0.5 text-muted-foreground hover:bg-muted hover:text-foreground disabled:cursor-not-allowed disabled:opacity-40 disabled:hover:bg-transparent disabled:hover:text-muted-foreground';

/** A disabled menu item still takes the pointer, so its title (the reason) shows; Radix never selects it. */
const REASON_ITEM_CLASS = 'data-[disabled]:pointer-events-auto data-[disabled]:cursor-not-allowed';

function reportError(error: unknown, fallback: string) {
  const problem = error instanceof ApiError ? error.problem : undefined;
  toast.error(problem?.detail ?? problem?.title ?? fallback);
}

function formatPages(pages: number): string {
  return Number.isInteger(pages) ? String(pages) : pages.toFixed(1);
}

function escapeRegExp(value: string): string {
  return value.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

/**
 * Wraps the first case-insensitive match of (already-trimmed) `query` in `text` with `<mark>`, or
 * returns `text` unchanged if there's no match. Matches with a regex against the original-case
 * `text` directly (rather than comparing lowercased copies) so the returned slice indices can't
 * desync from a case-fold that changes string length (e.g. Turkish İ under `.toLowerCase()`).
 */
function highlightMatch(text: string, query: string): React.ReactNode {
  const match = new RegExp(escapeRegExp(query), 'i').exec(text);
  if (!match) return text;
  const start = match.index;
  const end = start + match[0].length;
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
function SourceScopePill({ node, flat }: { node: OutlineNode; flat: readonly OutlineNode[] }) {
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
      className="min-w-0 flex-1 rounded-sm border border-input bg-background px-1 py-0.5 text-sm outline-none placeholder:text-muted-foreground focus:border-ring focus:ring-[3px] focus:ring-ring/50"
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
}: {
  node: OutlineNode;
  tabbable: boolean;
  actions: OutlineRowActions;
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
      className="w-11 shrink-0 [appearance:textfield] rounded-sm bg-transparent px-0.5 text-right font-mono text-[11px] text-foreground/70 tabular-nums outline-none hover:bg-muted focus:bg-background focus:text-foreground focus-visible:ring-[2px] focus-visible:ring-ring/50 [&::-webkit-inner-spin-button]:appearance-none"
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

/** The selected row's brief (`summary`): what the section must cover. Saved on blur. */
function BriefInput({
  node,
  indent,
  tabbable,
  actions,
}: {
  node: OutlineNode;
  indent: number;
  tabbable: boolean;
  actions: OutlineRowActions;
}) {
  return (
    // Width from the margins, never `100%` on top of the indent: it stays inside the pane.
    <div className="relative mt-0.5 mr-1.5 mb-1" style={{ marginLeft: `${indent}px` }}>
      <NotebookText
        aria-hidden="true"
        className="pointer-events-none absolute top-1.5 left-1.5 size-3 text-muted-foreground/70"
      />
      <textarea
        key={node.id + node.summary}
        aria-label="Brief"
        title="Brief"
        tabIndex={tabbable ? 0 : -1}
        defaultValue={node.summary}
        placeholder="Brief"
        rows={1}
        className="field-sizing-content max-h-40 min-h-6 w-full resize-none rounded-sm border border-transparent bg-transparent py-1 pr-1.5 pl-6 text-xs text-muted-foreground outline-none placeholder:text-muted-foreground hover:border-input focus:border-input focus:bg-background focus:text-foreground"
        onClick={(event) => event.stopPropagation()}
        onKeyDown={(event) => {
          event.stopPropagation();
          if (event.key === 'Escape') event.currentTarget.blur();
        }}
        onBlur={(event) => {
          const summary = event.currentTarget.value;
          if (summary !== node.summary) actions.onUpdate(node.id, { summary });
        }}
      />
    </div>
  );
}

function dropPosition(event: DragEvent<HTMLElement>): DropPosition {
  const box = event.currentTarget.getBoundingClientRect();
  const y = (event.clientY - box.top) / Math.max(1, box.height);
  return y < 0.3 ? 'before' : y > 0.7 ? 'after' : 'inside';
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
  isCollapsed,
  isGenerating,
  highlightQuery,
  structuralEditsDisabled,
  actions,
}: OutlineRowProps) {
  const { node, children } = entry;
  const hasChildren = children.length > 0;
  const collapsed = isCollapsed(node.id);
  const isSelected = selectedNodeId === node.id;
  const isEditing = editingId === node.id;
  const isPending = pendingId === node.id;
  const generating = isGenerating?.(node) ?? false;
  const rowRef = useRef<HTMLDivElement>(null);
  const isTabStop = tabStopId === node.id;
  const updateMutation = useUpdateOutlineNodeMutation(projectId, node.id);
  const drop = dropTarget?.nodeId === node.id ? dropTarget.position : null;
  const movable = !structuralEditsDisabled && !highlightQuery && !isPending;

  // Content lock (issue #113) - against `flat`, not `entry.children`: an active filter prunes
  // children out of the visible tree, and a parent must never look lockable because of that.
  const contentLockDisabledMessage = contentLockDisabledReason(node, flat);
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

  const indent = depth * 16 + 6;

  // A flat tree (`aria-level`, `aria-setsize`, `aria-posinset`): each treeitem holds only its own
  // line, actions and brief - named by its content, so its name is what it shows (label in name) -
  // and its sub-sections follow it.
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
        onClick={() => actions.onSelect(node.id)}
      >
        <ContextMenu>
          <ContextMenuTrigger asChild>
            <div
              data-row-line=""
              data-drop={drop ?? undefined}
              draggable={movable && !isEditing}
              className={cn(
                'relative flex items-center gap-1.5 rounded-md px-1.5 py-1 text-sm',
                isSelected ? 'bg-accent text-accent-foreground' : 'hover:bg-accent/50',
                drop === 'inside' && 'ring-2 ring-primary/60',
                drop === 'before' && 'shadow-[inset_0_2px_0_0_var(--color-primary)]',
                drop === 'after' && 'shadow-[inset_0_-2px_0_0_var(--color-primary)]',
              )}
              style={{ paddingLeft: `${indent}px` }}
              onDoubleClick={() => {
                if (!highlightQuery) actions.onStartEdit(node.id);
              }}
              onDragStart={(event) => {
                event.dataTransfer.effectAllowed = 'move';
                event.dataTransfer.setData('text/plain', node.title);
                actions.onDragStart(node.id);
              }}
              onDragOver={(event) => {
                if (actions.onDragOver(node.id, dropPosition(event))) event.preventDefault();
              }}
              onDrop={(event) => {
                event.preventDefault();
                actions.onDrop(node.id, dropPosition(event));
              }}
              onDragEnd={() => actions.onDragEnd()}
            >
              {movable ? (
                <GripVertical
                  aria-hidden="true"
                  className="absolute top-1/2 left-0 size-3 -translate-y-1/2 cursor-grab text-muted-foreground/60 opacity-0 group-hover:opacity-100"
                />
              ) : null}
              {hasChildren ? (
                <button
                  type="button"
                  tabIndex={-1}
                  aria-label={collapsed ? 'Expand' : 'Collapse'}
                  className="flex size-4 shrink-0 items-center justify-center text-muted-foreground hover:text-foreground"
                  onClick={(event) => {
                    event.stopPropagation();
                    actions.onToggleCollapse(node.id);
                  }}
                >
                  {collapsed ? (
                    <ChevronRight className="size-3.5" />
                  ) : (
                    <ChevronDown className="size-3.5" />
                  )}
                </button>
              ) : (
                <FileText aria-hidden="true" className="size-3.5 shrink-0 text-muted-foreground" />
              )}

              <span className="shrink-0 font-mono text-[11px] font-semibold text-foreground/70">
                {highlightQuery
                  ? highlightMatch(node.sectionNumber, highlightQuery)
                  : node.sectionNumber}
              </span>

              {isEditing ? (
                <TitleInput
                  node={node}
                  placeholder={
                    isPending ? (node.parentId ? 'New sub-section' : 'New section') : undefined
                  }
                  actions={actions}
                />
              ) : (
                <span
                  title={`${node.sectionNumber} ${node.title}`}
                  className="min-w-0 flex-1 truncate text-sm"
                >
                  {highlightQuery ? highlightMatch(node.title, highlightQuery) : node.title}
                </span>
              )}

              {isPending ? null : (
                <>
                  <SourceScopePill node={node} flat={flat} />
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
                  {isEditing ? null : (
                    <PagesInput node={node} tabbable={isTabStop} actions={actions} />
                  )}

                  {generating ? (
                    <Loader2
                      className="size-3 shrink-0 animate-spin text-primary transition-opacity group-hover:opacity-0"
                      aria-label="Generating"
                    />
                  ) : null}
                  <StatusBadge
                    status={rolledUpStatus(node, flat)}
                    className="ml-0.5 shrink-0 transition-opacity group-hover:opacity-0"
                  />
                </>
              )}
            </div>
          </ContextMenuTrigger>
          <ContextMenuContent
            onCloseAutoFocus={(event) => {
              // Rename and Add sub-section open a title field: focus goes there, not back to this row.
              if (editingId === null) return;
              event.preventDefault();
              rowRef.current
                ?.closest('[role="tree"]')
                ?.querySelector<HTMLInputElement>('input[aria-label="Title"]')
                ?.focus();
            }}
          >
            <ContextMenuItem
              disabled={Boolean(addChildDisabledMessage)}
              title={addChildDisabledMessage}
              className={REASON_ITEM_CLASS}
              onSelect={() => actions.onAddChild(node.id)}
            >
              Add sub-section
            </ContextMenuItem>
            <ContextMenuItem
              disabled={Boolean(addChildDisabledMessage)}
              title={addChildDisabledMessage}
              className={REASON_ITEM_CLASS}
              onSelect={() => actions.onPropose(node.id)}
            >
              Propose sections
            </ContextMenuItem>
            <ContextMenuItem
              onSelect={() => actions.onStartEdit(node.id)}
              disabled={Boolean(highlightQuery)}
            >
              Rename
              <ContextMenuShortcut>F2</ContextMenuShortcut>
            </ContextMenuItem>
            <ContextMenuItem
              disabled={Boolean(contentLockDisabledMessage)}
              title={contentLockDisabledMessage}
              className={REASON_ITEM_CLASS}
              onSelect={toggleContentLock}
            >
              {contentLockLabel}
            </ContextMenuItem>
            <ContextMenuSeparator />
            {(
              [
                ['up', 'Move up', 'Alt+↑'],
                ['down', 'Move down', 'Alt+↓'],
                ['outdent', 'Outdent', 'Alt+←'],
                ['indent', 'Indent', 'Alt+→'],
              ] as const
            ).map(([command, label, keys]) => (
              <ContextMenuItem
                key={command}
                disabled={!movable}
                title={structuralEditsDisabled ? STRUCTURE_LOCKED_MESSAGE : undefined}
                className={REASON_ITEM_CLASS}
                onSelect={() => actions.onStructural(node.id, command)}
              >
                {label}
                <ContextMenuShortcut>{keys}</ContextMenuShortcut>
              </ContextMenuItem>
            ))}
            <ContextMenuSeparator />
            <ContextMenuItem
              variant="destructive"
              disabled={structuralEditsDisabled}
              title={structuralEditsDisabled ? STRUCTURE_LOCKED_MESSAGE : undefined}
              className={REASON_ITEM_CLASS}
              onSelect={() => actions.onDelete(node.id)}
            >
              Delete
              <ContextMenuShortcut>Del</ContextMenuShortcut>
            </ContextMenuItem>
          </ContextMenuContent>
        </ContextMenu>

        {/* Outside the row line: shown on hover; keys and the context menu do the same. */}
        <div
          className={cn(
            // `opacity-0` alone still leaves the buttons hit-testable — `pointer-events-none`
            // keeps them inert until shown. Solid fill and `z-10`: the group sits on top of
            // the faded spinner/status badge, which would otherwise swallow its clicks.
            'pointer-events-none absolute top-1 right-1 z-10 flex items-center gap-0.5 rounded bg-accent px-0.5 opacity-0 shadow-sm transition-opacity group-hover:pointer-events-auto group-hover:opacity-100',
            (isEditing || isPending) && 'hidden',
          )}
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
            title={addChildDisabledMessage ?? 'Propose sections'}
            aria-label="Propose sections"
            disabled={Boolean(addChildDisabledMessage)}
            className={ROW_ACTION_CLASS}
            onClick={(event) => {
              event.stopPropagation();
              actions.onPropose(node.id);
            }}
          >
            <Sparkles className="size-3.5" />
          </button>
          <button
            type="button"
            tabIndex={-1}
            title={contentLockDisabledMessage ?? contentLockLabel}
            aria-label={contentLockLabel}
            aria-pressed={node.contentLocked}
            disabled={Boolean(contentLockDisabledMessage)}
            className={ROW_ACTION_CLASS}
            onClick={(event) => {
              event.stopPropagation();
              toggleContentLock();
            }}
          >
            {node.contentLocked ? <LockOpen className="size-3.5" /> : <Lock className="size-3.5" />}
          </button>
          <button
            type="button"
            tabIndex={-1}
            title={structuralEditsDisabled ? STRUCTURE_LOCKED_MESSAGE : 'Delete'}
            aria-label="Delete"
            disabled={structuralEditsDisabled}
            className={cn(ROW_ACTION_CLASS, 'hover:bg-destructive/10 hover:text-destructive')}
            onClick={(event) => {
              event.stopPropagation();
              actions.onDelete(node.id);
            }}
          >
            <Trash2 className="size-3.5" />
          </button>
        </div>

        {isSelected && !isEditing && !isPending && !highlightQuery ? (
          <BriefInput node={node} indent={indent + 20} tabbable={isTabStop} actions={actions} />
        ) : null}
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
              isCollapsed={isCollapsed}
              {...(isGenerating ? { isGenerating } : {})}
              {...(highlightQuery ? { highlightQuery } : {})}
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
