import { useState } from 'react';
import {
  ArrowRightLeft,
  Check,
  Loader2,
  GitMerge,
  Minus,
  MoveRight,
  PenLine,
  Plus,
  Undo2,
  X,
} from 'lucide-react';

import type { OutlineNode } from '@/api/types';
import { Button } from '@/components/ui/button';
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip';
import {
  draftBody,
  draftCounts,
  included,
  removesContent,
  type DraftChoices,
  type DraftRow,
} from '@/features/outline/draft';
import { reparseDraft } from '@/features/outline/hooks/use-outline-import';
import { discardDraft } from '@/features/outline/hooks/use-outline-proposal';
import type { OutlineEditor } from '@/features/outline/hooks/use-outline-editor';
import { cn } from '@/lib/utils';
import { useOutlineDraftStore, useProjectDraft } from '@/stores/outline-draft-store';

function stateLabel(row: DraftRow): string {
  if (row.state === 'added') return 'new';
  if (row.state === 'removed') return 'removed';
  if (row.renamedFrom && row.moved) return `renamed from ${row.renamedFrom}, moved`;
  if (row.renamedFrom) return `renamed from ${row.renamedFrom}`;
  return row.moved ? 'moved' : 'unchanged';
}

function DraftItem({
  row,
  depth,
  choices,
  merge,
  onToggle,
}: {
  row: DraftRow;
  depth: number;
  choices: DraftChoices;
  merge: boolean;
  onToggle: (key: string, keep: boolean) => void;
}) {
  const kept = included(row, choices, merge);
  const label = stateLabel(row);
  return (
    <li data-draft-state={row.state} data-kept={kept}>
      <div
        className={cn(
          'group flex items-center gap-1.5 rounded-md py-1 pr-1 text-sm',
          !kept && 'text-muted-foreground line-through',
          row.state === 'added' && kept && 'bg-success/10',
          row.state === 'removed' && kept && 'bg-warning/10',
        )}
        style={{ paddingLeft: `${depth * 16 + 6}px` }}
      >
        <span className="flex size-4 shrink-0 items-center justify-center" aria-hidden="true">
          {row.state === 'added' ? <Plus className="size-3.5 text-success" /> : null}
          {row.state === 'removed' ? <Minus className="size-3.5 text-destructive" /> : null}
          {row.state === 'matched' && row.renamedFrom ? (
            <PenLine className="size-3.5 text-warning-foreground" />
          ) : null}
          {row.state === 'matched' && !row.renamedFrom && row.moved ? (
            <MoveRight className="size-3.5 text-warning-foreground" />
          ) : null}
        </span>
        <span
          className="min-w-0 flex-1 truncate"
          title={row.renamedFrom ? `${row.renamedFrom} → ${row.title}` : row.title}
        >
          {row.title}
          <span className="sr-only">, {label}</span>
        </span>
        {row.targetPages != null ? (
          <span
            className="shrink-0 font-mono text-[11px] text-muted-foreground tabular-nums"
            title="Pages"
          >
            {row.targetPages}
            <span className="sr-only"> pages</span>
          </span>
        ) : null}
        {row.state !== 'matched' ? (
          <Tooltip>
            <TooltipTrigger asChild>
              <button
                type="button"
                aria-label={`Keep ${row.title}`}
                aria-pressed={kept}
                className="rounded p-0.5 text-muted-foreground opacity-60 group-hover:opacity-100 hover:bg-muted hover:text-foreground focus-visible:opacity-100"
                onClick={() => onToggle(row.key, !kept)}
              >
                {kept ? <X className="size-3.5" /> : <Undo2 className="size-3.5" />}
              </button>
            </TooltipTrigger>
            <TooltipContent>{kept ? 'Leave out' : 'Keep'}</TooltipContent>
          </Tooltip>
        ) : null}
      </div>
      {row.children.length > 0 ? (
        <ul>
          {row.children.map((child) => (
            <DraftItem
              key={child.key}
              row={child}
              depth={depth + 1}
              choices={choices}
              merge={merge}
              onToggle={onToggle}
            />
          ))}
        </ul>
      ) : null}
    </li>
  );
}

function countRemoved(rows: readonly DraftRow[], choices: DraftChoices, merge: boolean): number {
  return rows.reduce(
    (total, row) =>
      total +
      (row.state === 'removed' && !included(row, choices, merge) ? 1 : 0) +
      countRemoved(row.children, choices, merge),
    0,
  );
}

interface OutlineDraftTreeProps {
  projectId: string;
  flat: readonly OutlineNode[];
  editor: OutlineEditor;
  disabled: boolean;
  onApplied: () => void;
}

/**
 * The draft an import (or a proposal) would make of the outline, in the outline pane (issue #185):
 * new rows marked +, renamed or moved ones ~, removed ones −. Removed rows go when replacing and
 * stay when merging - merging is the default whenever one of them holds text - and every added or
 * removed row can be flipped on its own. Apply writes it in one undoable step.
 */
export function OutlineDraftTree({
  projectId,
  flat,
  editor,
  disabled,
  onApplied,
}: OutlineDraftTreeProps) {
  const draft = useProjectDraft(projectId);
  const patch = useOutlineDraftStore((state) => state.patch);
  const reset = useOutlineDraftStore((state) => state.reset);
  const [applying, setApplying] = useState(false);
  const rows = draft.rows ?? [];
  const counts = draftCounts(rows);
  const merge = draft.merge ?? removesContent(rows, flat);
  const going = countRemoved(rows, draft.choices, merge);
  // Nothing left to keep (every row left out) is not an outline to apply.
  const body = draftBody(rows, draft.choices, merge);

  async function apply() {
    if (applying) return;
    setApplying(true);
    const outcome = await editor.applyDraft(body, draft.etag);
    setApplying(false);
    if (outcome === 'applied') {
      reset(projectId);
      onApplied();
    } else if (outcome === 'stale') {
      reparseDraft(projectId);
    }
  }

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <div className="flex items-center justify-end gap-1 border-b px-2 py-1.5">
        {counts.removed > 0 ? (
          <Tooltip>
            <TooltipTrigger asChild>
              <Button
                type="button"
                variant="ghost"
                size="icon-sm"
                aria-label="Keep removed sections"
                aria-pressed={merge}
                onClick={() => patch(projectId, { merge: !merge, choices: {} })}
              >
                {merge ? (
                  <GitMerge className="size-3.5" />
                ) : (
                  <ArrowRightLeft className="size-3.5" />
                )}
              </Button>
            </TooltipTrigger>
            <TooltipContent>
              {merge ? 'Merge: removed sections stay' : 'Replace: removed sections go'}
            </TooltipContent>
          </Tooltip>
        ) : null}
        <Tooltip>
          <TooltipTrigger asChild>
            <Button
              type="button"
              variant="ghost"
              size="icon-sm"
              aria-label="Discard"
              onClick={() => discardDraft(projectId)}
            >
              <X className="size-3.5" />
            </Button>
          </TooltipTrigger>
          <TooltipContent>Discard</TooltipContent>
        </Tooltip>
        <Tooltip>
          <TooltipTrigger asChild>
            <Button
              type="button"
              size="sm"
              onClick={() => void apply()}
              disabled={disabled || draft.pending || applying || body.length === 0}
            >
              <Check aria-hidden="true" className="size-3.5" />
              {/* The name is "Apply" plus the counts it shows (label in name, WCAG 2.5.3). */}
              <span className="sr-only">Apply</span>
              <span className="font-mono text-[11px] tabular-nums">
                +{counts.added}
                <span className="sr-only"> new,</span> ~{counts.changed}
                <span className="sr-only"> changed,</span> −{going}
                <span className="sr-only"> removed</span>
              </span>
            </Button>
          </TooltipTrigger>
          <TooltipContent>Apply</TooltipContent>
        </Tooltip>
      </div>
      <p role="status" className="sr-only">
        {draft.proposal
          ? draft.pending
            ? 'Proposing'
            : draft.proposal.status === 'succeeded'
              ? 'Proposal ready'
              : ''
          : ''}
      </p>
      {draft.error ? (
        <p role="alert" className="border-b px-3 py-1.5 text-xs text-destructive">
          {draft.error}
        </p>
      ) : null}
      <ul
        aria-label="Draft outline"
        aria-busy={draft.pending || undefined}
        className="custom-scrollbar flex-1 overflow-auto p-1.5"
      >
        {rows.length === 0 && draft.pending ? (
          <li className="flex justify-center py-6 text-muted-foreground">
            <Loader2 aria-hidden="true" className="size-5 animate-spin" />
            <span className="sr-only">Proposing</span>
          </li>
        ) : null}
        {rows.map((row) => (
          <DraftItem
            key={row.key}
            row={row}
            depth={0}
            choices={draft.choices}
            merge={merge}
            onToggle={(key, keep) =>
              patch(projectId, { choices: { ...draft.choices, [key]: keep } })
            }
          />
        ))}
      </ul>
    </div>
  );
}
