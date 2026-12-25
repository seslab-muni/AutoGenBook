import { useContext } from 'react';
import { BookMarked, FileX } from 'lucide-react';

import { Button } from '@/components/ui/button';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip';
import { ReferenceText } from '@/features/editor/components/reference-text';
import { STATUS_ICON } from '@/features/editor/lib/citation-chip-classes';
import {
  CitationStatusContext,
  STATUS_LABEL,
  chipStatus,
  type CitationEvidence,
  type CitationStatus,
} from '@/features/editor/lib/citation-evidence';
import { parseKbKey, type SourceNames } from '@/features/editor/lib/citation-keys';
import {
  clusterReferences,
  describeCluster,
  type CitationRendering,
} from '@/features/editor/lib/citation-rendering';
import type { RagCitation } from '@/features/editor/lib/rag-citation';
import { cn } from '@/lib/utils';

/** A key's status as an icon with its name beside it (the one place a status is spelled out). */
export function StatusLine({ status, className }: { status: CitationStatus; className?: string }) {
  const Icon = STATUS_ICON[status];
  return (
    <span
      data-status={status}
      className={cn(
        'inline-flex items-center gap-1 font-sans text-xs',
        status === 'flagged' ? 'font-semibold text-warning-text' : 'text-muted-foreground',
        className,
      )}
    >
      <Icon className="size-3.5 shrink-0" aria-hidden="true" />
      {STATUS_LABEL[status]}
    </span>
  );
}

/** The cited source is no longer in the project: its excerpt is still what the run read. */
function RemovedSource() {
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <span className="inline-flex text-muted-foreground" tabIndex={0}>
          <FileX className="size-3.5" aria-hidden="true" />
          <span className="sr-only">Source removed from the project</span>
        </span>
      </TooltipTrigger>
      <TooltipContent>Source removed from the project</TooltipContent>
    </Tooltip>
  );
}

export interface OpenCitation {
  signature: string;
  /** Where its marker starts in the section's text, when known: picks its status. */
  offset: number | null;
}

interface CitationEvidenceDialogProps {
  open: OpenCitation | null;
  onClose: () => void;
  citationsById: ReadonlyMap<string, RagCitation>;
  evidenceByKey: ReadonlyMap<string, CitationEvidence>;
  sourceNames: SourceNames;
  rendering: CitationRendering;
  /** The sources drawer at the bibliography (what a chip's click opened before issue #367). */
  onShowSources: () => void;
}

/**
 * What stands behind a citation (issue #367): per key, the status of the system's citation check,
 * the source and page, and the excerpt the engine read for that key (scrolls when long). Reading,
 * so every member sees it.
 */
export function CitationEvidenceDialog({
  open,
  onClose,
  citationsById,
  evidenceByKey,
  sourceNames,
  rendering,
  onShowSources,
}: CitationEvidenceDialogProps) {
  const statuses = useContext(CitationStatusContext);
  const signature = open?.signature ?? '';
  const cluster = open ? chipStatus(statuses, signature, open.offset) : null;
  const readOf = new Map(cluster?.keys.map((k) => [k.key, k]) ?? []);
  const references = open
    ? clusterReferences(signature, citationsById, sourceNames, rendering)
    : [];
  const label = open ? describeCluster(signature, citationsById, sourceNames, rendering).label : '';

  return (
    <Dialog open={open !== null} onOpenChange={(next) => (next ? undefined : onClose())}>
      <DialogContent className="max-h-[85vh] max-w-2xl overflow-hidden sm:max-w-2xl">
        <DialogHeader className="flex-row items-center gap-2 pr-6">
          <DialogTitle className="min-w-0 truncate">{label}</DialogTitle>
          <Button
            type="button"
            variant="ghost"
            size="icon-sm"
            aria-label="Show in the sources"
            title="Show in the sources"
            className="ml-auto shrink-0"
            onClick={() => {
              onClose();
              onShowSources();
            }}
          >
            <BookMarked />
          </Button>
          <DialogDescription className="sr-only">
            The cited passage, its source and page, and the automatic check of this citation.
          </DialogDescription>
        </DialogHeader>
        <div className="-mx-6 flex max-h-[65vh] flex-col gap-5 overflow-y-auto px-6 pb-1">
          {references.map((reference) => (
            <section
              key={reference.entry?.kbSourceId ?? reference.fallback}
              className="flex flex-col gap-3"
            >
              <p className="flex items-start gap-1.5 font-serif text-sm leading-snug">
                {reference.entry?.label ? (
                  <span className="mt-0.5 font-sans text-xs font-semibold text-muted-foreground">
                    {reference.entry.label}
                  </span>
                ) : null}
                <span className="min-w-0 break-words">
                  {reference.entry ? (
                    <ReferenceText markdown={reference.entry.markdown} />
                  ) : (
                    reference.fallback
                  )}
                </span>
                {removed(reference.passages[0]?.key, citationsById, sourceNames) ? (
                  <RemovedSource />
                ) : null}
              </p>
              {reference.passages.map((passage) => {
                const read = readOf.get(passage.key);
                // The excerpt this citation read, else what the run read for its key, else the snippet.
                const excerpt =
                  read?.excerpt || evidenceByKey.get(passage.key)?.excerpt || passage.snippet || '';
                return (
                  <div
                    key={passage.key}
                    data-citation-key={passage.key}
                    className="flex flex-col gap-1.5 border-l-2 pl-3"
                  >
                    <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
                      {read ? <StatusLine status={read.status} /> : null}
                      {passage.locator ? (
                        <span className="font-sans text-xs font-semibold">{passage.locator}</span>
                      ) : null}
                    </div>
                    {excerpt ? (
                      <blockquote className="font-serif text-sm leading-relaxed break-words whitespace-pre-wrap text-foreground/90">
                        {excerpt}
                      </blockquote>
                    ) : null}
                  </div>
                );
              })}
            </section>
          ))}
        </div>
      </DialogContent>
    </Dialog>
  );
}

/** A KB key whose source the run recorded but the project no longer has. */
function removed(
  key: string | undefined,
  citationsById: ReadonlyMap<string, RagCitation>,
  sourceNames: SourceNames,
): boolean {
  if (!key) return false;
  const sourceId = parseKbKey(key)?.sourceId ?? citationsById.get(key)?.kbSourceId;
  return Boolean(sourceId) && sourceNames.size > 0 && !sourceNames.has(sourceId!);
}
