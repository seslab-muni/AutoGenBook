import { BookMarked } from 'lucide-react';

import {
  CHIP_CLASS,
  CHIP_RESOLVED,
  CHIP_UNRESOLVED,
} from '@/features/editor/lib/citation-chip-classes';
import { describeCitation, type SourceNames } from '@/features/editor/lib/citation-keys';
import type { RagCitation } from '@/features/editor/lib/rag-citation';
import { cn } from '@/lib/utils';

interface CitationChipProps {
  citeKey: string;
  citation: RagCitation | undefined;
  sourceNames: SourceNames;
  onClick: ((citeKey: string) => void) | undefined;
}

/**
 * Inline chip rendered for every citation marker (`remarkCitations`), labelled by
 * `describeCitation` (file name and page). A resolved chip hands its key to `onClick` (the sources
 * drawer's Citations list); an unresolved one stays a muted chip so a stale or mistyped key is
 * still visible rather than silently swallowed.
 */
export function CitationChip({ citeKey, citation, sourceNames, onClick }: CitationChipProps) {
  const { label, title, resolved } = describeCitation(citeKey, citation, sourceNames);
  const clickable = resolved && onClick;

  return (
    <button
      type="button"
      data-testid={`citation-chip-${citeKey}`}
      disabled={!clickable}
      onClick={clickable ? () => onClick(citeKey) : undefined}
      title={title}
      className={cn(CHIP_CLASS, resolved ? CHIP_RESOLVED : CHIP_UNRESOLVED)}
    >
      <BookMarked className="size-3 shrink-0" />
      <span className="truncate">{label}</span>
    </button>
  );
}
