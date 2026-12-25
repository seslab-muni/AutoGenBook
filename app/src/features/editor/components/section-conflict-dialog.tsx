import { useMemo } from 'react';
import { useQuery } from '@tanstack/react-query';

import { outline as outlineQueries } from '@/api/queries/outline';
import { Button } from '@/components/ui/button';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import { Skeleton } from '@/components/ui/skeleton';
import { buildDiffBlocks } from '@/features/editor/lib/diff-view';
import { DiffBlockView } from '@/features/editor/margin/suggestion-diff';
import { problemMessage } from '@/features/editor/margin/errors';
import { formatRelativeTime } from '@/features/runs/lib/run-format';

/** The other version as the comparison showed it: what a choice made in it is based on. */
export interface SeenVersion {
  raw: string;
  hash: string;
}

interface SectionConflictDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  projectId: string;
  nodeId: string;
  /** The editor's unsaved text, compared with what the server holds now. */
  draft: string;
  onKeepMine: (seen: SeenVersion) => void;
  onTakeTheirs: (seen: SeenVersion) => void;
}

const LABELS = { removed: 'Only in theirs', added: 'Only in yours' };
const CONTEXT = 120;

/**
 * The section was changed elsewhere while it had unsaved edits (issue #364): the stored text and
 * the draft side by side as one diff - struck through what only theirs has, underlined what only
 * yours has, i.e. what keeping yours would change - and the two choices, both based on exactly the
 * version shown here (a newer one arriving meanwhile is refused again on save).
 */
export function SectionConflictDialog({
  open,
  onOpenChange,
  projectId,
  nodeId,
  draft,
  onKeepMine,
  onTakeTheirs,
}: SectionConflictDialogProps) {
  const compare = useQuery({ ...outlineQueries.compare(projectId, nodeId, draft), enabled: open });
  const data = compare.data;
  const blocks = useMemo(
    () => (data ? buildDiffBlocks(data.content, data.hunks, { context: CONTEXT }) : []),
    [data],
  );
  const seen = data ? { raw: data.content, hash: data.contentHash } : null;
  // Who wrote the other version and when: the newest entry of the section's history (issue #364).
  const versions = useQuery({ ...outlineQueries.versions(projectId, nodeId), enabled: open });
  const latest = versions.data?.[0];

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="flex max-h-[calc(100dvh-2rem)] flex-col gap-4 sm:max-w-3xl">
        <DialogHeader>
          <DialogTitle>Changed elsewhere</DialogTitle>
          {latest && data && latest.contentHash === data.contentHash ? (
            <p className="text-xs text-muted-foreground">
              {latest.authorName ? `${latest.authorName} · ` : ''}
              <time dateTime={latest.updatedAt} title={new Date(latest.updatedAt).toLocaleString()}>
                {formatRelativeTime(latest.updatedAt) ?? ''}
              </time>
            </p>
          ) : null}
          <DialogDescription className="flex flex-wrap items-center gap-2">
            <del className="rounded-sm bg-destructive/15 px-1 text-foreground decoration-destructive">
              Theirs
            </del>
            <ins className="rounded-sm bg-success/15 px-1 text-foreground decoration-success decoration-2 underline-offset-2">
              Yours
            </ins>
          </DialogDescription>
        </DialogHeader>
        <div
          className="custom-scrollbar -mx-1 flex min-h-0 flex-1 flex-col gap-1.5 overflow-y-auto px-1"
          aria-label="Differences"
          role="region"
          tabIndex={0}
        >
          {compare.isPending ? (
            <>
              <Skeleton className="h-16 w-full" />
              <Skeleton className="h-16 w-full" />
            </>
          ) : compare.isError ? (
            <p role="alert" className="text-sm text-destructive">
              {problemMessage(compare.error)}
            </p>
          ) : blocks.length === 0 ? (
            <p className="text-sm text-muted-foreground">Same text.</p>
          ) : (
            blocks.map((block, index) => (
              <DiffBlockView
                key={block.hunkIndex}
                block={block}
                position={index + 1}
                total={blocks.length}
                labels={LABELS}
              />
            ))
          )}
        </div>
        <DialogFooter>
          <Button
            type="button"
            variant="outline"
            disabled={!seen}
            onClick={() => seen && onTakeTheirs(seen)}
          >
            Take theirs
          </Button>
          <Button type="button" disabled={!seen} onClick={() => seen && onKeepMine(seen)}>
            Keep mine
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
