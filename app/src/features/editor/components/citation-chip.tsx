import { useContext } from 'react';
import { BookMarked } from 'lucide-react';

import {
  CHIP_CLASS,
  CHIP_RESOLVED,
  CHIP_STATUS,
  CHIP_UNRESOLVED,
  STATUS_ICON,
} from '@/features/editor/lib/citation-chip-classes';
import {
  CitationOffsetBase,
  CitationStatusContext,
  STATUS_LABEL,
  chipStatus,
} from '@/features/editor/lib/citation-evidence';
import type { SourceNames } from '@/features/editor/lib/citation-keys';
import {
  CitationRenderingContext,
  describeCluster,
  parentheticalInner,
} from '@/features/editor/lib/citation-rendering';
import type { RagCitation } from '@/features/editor/lib/rag-citation';
import { cn } from '@/lib/utils';

interface CitationChipProps {
  /** The cluster's signature: its marker keys, `|`-joined. */
  signature: string;
  citationsById: ReadonlyMap<string, RagCitation>;
  sourceNames: SourceNames;
  onClick: ((signature: string, offset: number | null) => void) | undefined;
  /** Where its marker starts in the section's text (UTF-16), when known: picks its status. */
  offset?: number | null;
  /**
   * The cluster opens a parenthesis a figure reference after it closes ("(9, s. 1; tab. 2.1)",
   * `remarkJoinedReferences`): the chip shows its rendering without the parentheses, the opening
   * one printed before it.
   */
  opensParenthesis?: boolean;
}

/**
 * Inline chip rendered for every citation cluster (`remarkCitations`), reading as the project's
 * style renders it (`describeCluster`); a cluster not rendered yet reads as its sources' names. Its
 * card (`CitationCard`, found by `data-cite-signature`) peeks on a hovering pointer's rest or on
 * keyboard focus; a resolved chip hands its signature to `onClick` on a click, a tap or the
 * keyboard, which pins the card. An unresolved one stays a muted chip so a stale or mistyped key is
 * still visible.
 */
export function CitationChip({
  signature,
  citationsById,
  sourceNames,
  onClick,
  opensParenthesis = false,
  offset: localOffset = null,
}: CitationChipProps) {
  const rendering = useContext(CitationRenderingContext);
  const base = useContext(CitationOffsetBase);
  const offset = localOffset === null ? null : base + localOffset;
  const statuses = useContext(CitationStatusContext);
  const described = describeCluster(signature, citationsById, sourceNames, rendering);
  const { resolved } = described;
  // A cluster no source answers has nothing the check could have read: no status.
  const status = resolved ? (chipStatus(statuses, signature, offset)?.status ?? null) : null;
  const inner = opensParenthesis ? parentheticalInner(described.label) : null;
  const label = inner ?? described.label;
  const clickable = resolved && onClick;
  const Icon = status ? STATUS_ICON[status] : BookMarked;

  const chip = (
    <button
      type="button"
      data-testid={`citation-chip-${signature}`}
      data-cite-signature={signature}
      data-cite-status={status ?? undefined}
      data-cite-offset={offset ?? undefined}
      aria-disabled={!clickable || undefined}
      // A click pins its card, the passage and its check (issues #367, #485): a non-modal dialog.
      aria-haspopup={clickable ? 'dialog' : undefined}
      onClick={clickable ? () => onClick(signature, offset) : undefined}
      className={cn(
        CHIP_CLASS,
        resolved ? CHIP_RESOLVED : CHIP_UNRESOLVED,
        resolved && status && CHIP_STATUS[status],
      )}
    >
      <Icon className="size-3 shrink-0" aria-hidden="true" />
      <span className="truncate">{label}</span>
      {status ? <span className="sr-only">, {STATUS_LABEL[status]}</span> : null}
    </button>
  );
  return inner === null ? chip : <>({chip}</>;
}
