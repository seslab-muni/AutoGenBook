import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { RotateCcw, Sparkles, UserPen } from 'lucide-react';
import { toast } from 'sonner';

import { digests, useRestoreDigestMutation } from '@/api/queries/digests';
import type { ChapterDigestVersion } from '@/api/types';
import { Button } from '@/components/ui/button';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import { problemMessage } from '@/features/editor/margin/errors';
import { formatRelativeTime } from '@/features/runs/lib/run-format';
import { cn } from '@/lib/utils';

interface DigestHistoryDialogProps {
  projectId: string;
  chapterId: string;
  contentHash: string;
  canRestore: boolean;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}

const KIND_ICON = { run: Sparkles, edit: UserPen, restore: RotateCcw } as const;
const KIND_LABEL = { run: 'Drafted', edit: 'Edited', restore: 'Restored' } as const;

/** The digest's texts, newest first: drafted by runs, edited and restored by people (issue #449). */
export function DigestHistoryDialog({
  projectId,
  chapterId,
  contentHash,
  canRestore,
  open,
  onOpenChange,
}: DigestHistoryDialogProps) {
  const { data: versions } = useQuery({ ...digests.versions(projectId, chapterId), enabled: open });
  const restore = useRestoreDigestMutation(projectId, chapterId);
  const [selected, setSelected] = useState<string | null>(null);
  const shown: ChapterDigestVersion | undefined =
    versions?.find((v) => v.id === selected) ?? versions?.[0];
  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        if (!next) setSelected(null);
        onOpenChange(next);
      }}
    >
      <DialogContent className="max-w-3xl">
        <DialogHeader>
          <DialogTitle>History</DialogTitle>
          <DialogDescription className="sr-only">
            The texts of the chapter's summary and key terms, newest first.
          </DialogDescription>
        </DialogHeader>
        <div className="grid max-h-[60vh] grid-cols-[14rem_1fr] gap-4">
          <ul className="custom-scrollbar space-y-1 overflow-auto" aria-label="Versions">
            {(versions ?? []).map((version) => {
              const Icon = KIND_ICON[version.kind];
              return (
                <li key={version.id}>
                  <button
                    type="button"
                    aria-pressed={shown?.id === version.id}
                    onClick={() => setSelected(version.id)}
                    className={cn(
                      'flex w-full items-center gap-2 rounded-md px-2 py-1.5 text-left text-xs hover:bg-muted',
                      shown?.id === version.id && 'bg-muted',
                    )}
                  >
                    <Icon aria-hidden="true" className="size-3.5 shrink-0" />
                    <span className="min-w-0 flex-1 truncate">
                      {KIND_LABEL[version.kind]}
                      {version.author ? ` · ${version.author}` : ''}
                    </span>
                    <time
                      className={cn(
                        'shrink-0',
                        shown?.id === version.id ? 'text-foreground' : 'text-muted-foreground',
                      )}
                      dateTime={version.updatedAt}
                      title={new Date(version.updatedAt).toLocaleString()}
                    >
                      {formatRelativeTime(version.updatedAt)}
                    </time>
                  </button>
                </li>
              );
            })}
          </ul>
          <div className="custom-scrollbar space-y-3 overflow-auto font-serif text-sm">
            {shown ? (
              <>
                <p className="whitespace-pre-wrap">{shown.summary}</p>
                <ul className="space-y-1">
                  {shown.terms.map((term, index) => (
                    <li key={`${term.term}-${index}`}>
                      <span className="font-semibold">{term.term}</span>: {term.definition}
                    </li>
                  ))}
                </ul>
                {canRestore && shown.id !== versions?.[0]?.id ? (
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    disabled={restore.isPending}
                    onClick={() =>
                      restore.mutate(
                        { versionId: shown.id, expectedContentHash: contentHash },
                        {
                          onSuccess: () => onOpenChange(false),
                          onError: (error) => toast.error(problemMessage(error)),
                        },
                      )
                    }
                  >
                    <RotateCcw />
                    Restore
                  </Button>
                ) : null}
              </>
            ) : null}
          </div>
        </div>
      </DialogContent>
    </Dialog>
  );
}
