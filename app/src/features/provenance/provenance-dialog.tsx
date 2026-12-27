import { useQuery } from '@tanstack/react-query';
import { ListChecks, ScrollText } from 'lucide-react';

import { provenance } from '@/api/queries/provenance';
import { useUpdateProjectMutation } from '@/api/queries/projects';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import { Skeleton } from '@/components/ui/skeleton';
import { Switch } from '@/components/ui/switch';
import { useProjectAccess } from '@/features/projects/access';
import { problemMessage } from '@/features/editor/margin/errors';
import { useUiStore } from '@/stores/ui-store';

import { DigestRecordFacts, SectionRecordFacts } from './section-record';

/** "## Jak text vznikl {.unnumbered}" -> "Jak text vznikl". */
function headingText(markdown: string): string {
  return markdown.replace(/^#+\s*/, '').replace(/\s*\{\.unnumbered\}\s*$/, '');
}

/**
 * How the book's text came to be (issue #384): the statement an export closes with, as it will
 * read, a switch that puts it into the exports, and every section's record.
 */
export function ProvenanceDialog({ projectId }: { projectId: string }) {
  const activeModal = useUiStore((state) => state.activeModal);
  const closeModal = useUiStore((state) => state.closeModal);
  const open = activeModal === 'provenance';
  const { data, isPending, error } = useQuery({ ...provenance.book(projectId), enabled: open });
  const { can } = useProjectAccess();
  const update = useUpdateProjectMutation(projectId);
  const [heading, ...paragraphs] = data?.statement ?? [];
  const enabled = update.isPending
    ? Boolean(update.variables?.aiStatement)
    : Boolean(data?.enabled);

  return (
    <Dialog open={open} onOpenChange={(next) => !next && closeModal()}>
      <DialogContent className="flex max-h-[85vh] flex-col gap-4 overflow-hidden sm:max-w-3xl">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2">
            <ScrollText className="size-4" aria-hidden="true" />
            How the text came to be
          </DialogTitle>
          <DialogDescription className="sr-only">
            The record of how each section was written, and the statement exports can close with.
          </DialogDescription>
        </DialogHeader>
        {isPending ? (
          <Skeleton className="h-40 w-full" />
        ) : error ? (
          <p role="alert" className="text-sm text-destructive-text">
            {problemMessage(error)}
          </p>
        ) : data ? (
          <div className="custom-scrollbar flex min-h-0 flex-col gap-5 overflow-y-auto pr-1">
            <section
              aria-labelledby="ai-statement"
              className="flex flex-col gap-2 rounded-lg border p-4"
            >
              <div className="flex items-center justify-between gap-3">
                <h3 id="ai-statement" className="text-sm font-semibold" lang={data.language}>
                  {heading ? headingText(heading) : ''}
                </h3>
                <label className="flex shrink-0 items-center gap-2 text-xs text-muted-foreground">
                  In exports
                  <Switch
                    aria-label="Statement in exports"
                    checked={enabled}
                    disabled={!can.settings || update.isPending}
                    onCheckedChange={(checked) => update.mutate({ aiStatement: checked })}
                  />
                </label>
              </div>
              <div className="flex flex-col gap-2 text-sm" lang={data.language}>
                {paragraphs.map((paragraph) => (
                  <p key={paragraph}>{paragraph}</p>
                ))}
              </div>
            </section>
            <ol className="flex flex-col divide-y" aria-label="Sections">
              {data.sections.map((section) => (
                <li key={section.nodeId} className="flex flex-col gap-1.5 py-3">
                  <p className="flex items-center gap-2 text-sm font-medium">
                    <span className="text-muted-foreground tabular-nums">{section.number}</span>
                    <span className="min-w-0 truncate">{section.title}</span>
                  </p>
                  <SectionRecordFacts record={section} />
                </li>
              ))}
            </ol>
            {(data.digests ?? []).length > 0 ? (
              <ol className="flex flex-col divide-y border-t" aria-label="Chapter summaries">
                {(data.digests ?? []).map((digest) => (
                  <li key={digest.nodeId} className="flex flex-col gap-1.5 py-3">
                    <p className="flex items-center gap-2 text-sm font-medium">
                      <ListChecks
                        className="size-3.5 shrink-0 text-muted-foreground"
                        role="img"
                        aria-label="Summary and key terms"
                      />
                      <span className="text-muted-foreground tabular-nums">{digest.number}</span>
                      <span className="min-w-0 truncate">{digest.title}</span>
                    </p>
                    <DigestRecordFacts record={digest} />
                  </li>
                ))}
              </ol>
            ) : null}
          </div>
        ) : null}
      </DialogContent>
    </Dialog>
  );
}
