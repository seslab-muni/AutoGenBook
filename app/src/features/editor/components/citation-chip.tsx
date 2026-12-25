import { useContext } from 'react';
import { BookMarked } from 'lucide-react';

import {
  CHIP_CLASS,
  CHIP_RESOLVED,
  CHIP_UNRESOLVED,
} from '@/features/editor/lib/citation-chip-classes';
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
  onClick: ((signature: string) => void) | undefined;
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
 * full references show in the `CitationPopover` on hover or focus (`data-cite-signature`). A
 * resolved chip hands its signature to `onClick` (the sources drawer's bibliography); an
 * unresolved one stays a muted chip so a stale or mistyped key is still visible.
 */
export function CitationChip({
  signature,
  citationsById,
  sourceNames,
  onClick,
  opensParenthesis = false,
}: CitationChipProps) {
  const rendering = useContext(CitationRenderingContext);
  const described = describeCluster(signature, citationsById, sourceNames, rendering);
  const { resolved } = described;
  const inner = opensParenthesis ? parentheticalInner(described.label) : null;
  const label = inner ?? described.label;
  const clickable = resolved && onClick;

  const chip = (
    <button
      type="button"
      data-testid={`citation-chip-${signature}`}
      data-cite-signature={signature}
      aria-disabled={!clickable || undefined}
      onClick={clickable ? () => onClick(signature) : undefined}
      className={cn(CHIP_CLASS, resolved ? CHIP_RESOLVED : CHIP_UNRESOLVED)}
    >
      <BookMarked className="size-3 shrink-0" aria-hidden="true" />
      <span className="truncate">{label}</span>
    </button>
  );
  return inner === null ? chip : <>({chip}</>;
}
