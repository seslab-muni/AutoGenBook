import { useMemo, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import {
  FileText,
  History,
  ListChecks,
  Pencil,
  Play,
  RotateCcw,
  Sparkles,
  type LucideIcon,
} from 'lucide-react';

import { outline as outlineQueries } from '@/api/queries/outline';
import type { SectionVersion } from '@/api/types';
import { Button } from '@/components/ui/button';
import { Dialog, DialogContent, DialogHeader, DialogTitle } from '@/components/ui/dialog';
import { Skeleton } from '@/components/ui/skeleton';
import { buildDiffBlocks } from '@/features/editor/lib/diff-view';
import { provenance } from '@/api/queries/provenance';
import { problemMessage } from '@/features/editor/margin/errors';
import { SectionRecordFacts } from '@/features/provenance/section-record';
import { DiffBlockView } from '@/features/editor/margin/suggestion-diff';
import { formatRelativeTime } from '@/features/runs/lib/run-format';
import { cn } from '@/lib/utils';

const KINDS: Record<SectionVersion['kind'], { icon: LucideIcon; label: string }> = {
  run: { icon: Play, label: 'Run' },
  draft: { icon: FileText, label: 'Draft before review' },
  review: { icon: ListChecks, label: 'Review round' },
  edit: { icon: Pencil, label: 'Edited' },
  suggestion: { icon: Sparkles, label: 'Suggestion accepted' },
  restore: { icon: RotateCcw, label: 'Restored' },
  earlier: { icon: History, label: 'Earlier text' },
};

function versionLabel(version: Pick<SectionVersion, 'kind' | 'round'>): string {
  const { label } = KINDS[version.kind];
  return version.kind === 'review' && version.round != null ? `${label} ${version.round}` : label;
}

const LABELS = { removed: 'Only now', added: 'Only in this version' };
const CONTEXT = 120;

interface SectionHistoryDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  projectId: string;
  nodeId: string;
  /** The hash of the section's saved text now: a comparison is made against exactly that text. */
  currentHash: string | null;
  /** Why Restore is not offered now (role, a run writing the section, a pending choice), else null. */
  restoreBlocked: string | null;
  /** Restores the version; resolves when the section holds it, rejects with the reason it did not. */
  onRestore: (version: SectionVersion) => Promise<void>;
}

/**
 * The section's earlier texts (issue #364): who wrote each and when, the chosen one compared with the
 * text now - struck through what only the text now has, underlined what only that version has, i.e.
 * what restoring it would change - and Restore, which saves it as a new version (nothing is removed).
 */
export default function SectionHistoryDialog({
  open,
  onOpenChange,
  projectId,
  nodeId,
  currentHash,
  restoreBlocked,
  onRestore,
}: SectionHistoryDialogProps) {
  const versions = useQuery({ ...outlineQueries.versions(projectId, nodeId), enabled: open });
  const record = useQuery({ ...provenance.section(projectId, nodeId), enabled: open });
  const items = versions.data ?? [];
  const [chosenId, setChosenId] = useState<string | null>(null);
  const chosen =
    items.find((item) => item.id === chosenId) ?? items.find((item) => !item.current) ?? null;
  const detail = useQuery({
    ...outlineQueries.version(projectId, nodeId, chosen?.id ?? ''),
    enabled: open && !!chosen,
  });
  const compare = useQuery({
    ...outlineQueries.compare(
      projectId,
      nodeId,
      detail.data?.contentMarkdown ?? '',
      currentHash ?? '',
    ),
    enabled: open && detail.data !== undefined,
  });
  const blocks = useMemo(
    () =>
      compare.data
        ? buildDiffBlocks(compare.data.content, compare.data.hunks, { context: CONTEXT })
        : [],
    [compare.data],
  );
  const [restoring, setRestoring] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const now = new Date();

  async function restore(version: SectionVersion) {
    setRestoring(true);
    setError(null);
    try {
      await onRestore(version);
      onOpenChange(false);
    } catch (reason) {
      setError(problemMessage(reason));
    } finally {
      setRestoring(false);
    }
  }

  // Compared with the saved text (the editor's unsaved edits are not part of it).
  const sameAsNow = chosen ? compare.data?.hunks.length === 0 : false;

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="flex h-[min(44rem,calc(100dvh-2rem))] flex-col gap-4 sm:max-w-5xl">
        <DialogHeader>
          <DialogTitle>History</DialogTitle>
        </DialogHeader>
        {/* Issue #384: how this section's text came to be, in one glance. */}
        {record.data ? <SectionRecordFacts record={record.data} /> : null}
        <div className="grid min-h-0 flex-1 grid-cols-1 gap-4 sm:grid-cols-[18rem_1fr]">
          <ul
            className="custom-scrollbar flex min-h-0 flex-col gap-0.5 overflow-y-auto"
            aria-label="Versions"
          >
            {versions.isPending ? (
              <Skeleton className="h-12 w-full" />
            ) : versions.isError ? (
              <li role="alert" className="text-sm text-destructive">
                {problemMessage(versions.error)}
              </li>
            ) : items.length === 0 ? (
              <li className="text-sm text-muted-foreground">No earlier versions.</li>
            ) : (
              items.map((item) => {
                const { icon: Icon } = KINDS[item.kind];
                const selected = item.id === chosen?.id;
                return (
                  <li key={item.id}>
                    <button
                      type="button"
                      aria-pressed={selected}
                      onClick={() => setChosenId(item.id)}
                      className={cn(
                        'flex w-full items-start gap-2 rounded-md px-2 py-1.5 text-left text-xs hover:bg-muted',
                        selected && 'bg-muted',
                      )}
                    >
                      <Icon className="mt-0.5 size-3.5 shrink-0" aria-hidden="true" />
                      <span className="min-w-0 flex-1">
                        <span className="block truncate font-medium text-foreground">
                          {versionLabel(item)}
                          {item.current ? (
                            <span className="ml-1.5 font-normal text-muted-foreground">· now</span>
                          ) : null}
                        </span>
                        <span className="block truncate text-muted-foreground">
                          {item.authorName ? `${item.authorName} · ` : ''}
                          <time
                            dateTime={item.updatedAt}
                            title={new Date(item.updatedAt).toLocaleString()}
                          >
                            {formatRelativeTime(item.updatedAt, now) ?? ''}
                          </time>
                          {` · ${item.words.toLocaleString()} w`}
                        </span>
                      </span>
                    </button>
                  </li>
                );
              })
            )}
          </ul>
          <div className="flex min-h-0 flex-col gap-3">
            <div
              className="custom-scrollbar flex min-h-0 flex-1 flex-col gap-1.5 overflow-y-auto"
              role="region"
              aria-label="Differences from the text now"
              tabIndex={0}
            >
              {!chosen ? null : detail.isError || compare.isError ? (
                <p role="alert" className="text-sm text-destructive">
                  {problemMessage(detail.error ?? compare.error)}
                </p>
              ) : !compare.data ? (
                <>
                  <Skeleton className="h-16 w-full" />
                  <Skeleton className="h-16 w-full" />
                </>
              ) : sameAsNow ? (
                <p className="text-sm text-muted-foreground">Same text as now.</p>
              ) : (
                <>
                  <p className="flex flex-wrap items-center gap-2 text-xs">
                    <del className="rounded-sm bg-destructive/15 px-1 text-foreground decoration-destructive">
                      Now
                    </del>
                    <ins className="rounded-sm bg-success/15 px-1 text-foreground decoration-success decoration-2 underline-offset-2">
                      {versionLabel(chosen)}
                    </ins>
                  </p>
                  {blocks.map((block, index) => (
                    <DiffBlockView
                      key={block.hunkIndex}
                      block={block}
                      position={index + 1}
                      total={blocks.length}
                      labels={LABELS}
                    />
                  ))}
                </>
              )}
            </div>
            {error ? (
              <p role="alert" className="text-sm text-destructive">
                {error}
              </p>
            ) : null}
            <div className="flex justify-end">
              <Button
                type="button"
                disabled={!chosen || sameAsNow || restoring || restoreBlocked !== null}
                title={restoreBlocked ?? undefined}
                onClick={() => chosen && void restore(chosen)}
              >
                <RotateCcw aria-hidden="true" />
                Restore
              </Button>
            </div>
          </div>
        </div>
      </DialogContent>
    </Dialog>
  );
}
