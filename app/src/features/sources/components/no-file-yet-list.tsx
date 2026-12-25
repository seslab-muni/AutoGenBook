import { useRef, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { FileUp, Loader2, Trash2 } from 'lucide-react';
import { toast } from 'sonner';

import { ApiError } from '@/api/client';
import { library, useRemoveLibraryEntryMutation } from '@/api/queries/library';
import { useAddSourceMutation } from '@/api/queries/sources';
import type { LibraryEntry } from '@/api/types';
import { uploadFile } from '@/api/upload';
import { Button } from '@/components/ui/button';
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip';
import { issuedYear, referenceText, shortAuthors } from '@/features/sources/lib/csl';
import { fold } from '@/lib/text-match';

interface NoFileYetListProps {
  projectId: string;
  canChange: boolean;
  /** The dialog's search text. */
  search: string;
}

/** Issue #375: imported references no source is yet - not citable until a file is attached. */
export function NoFileYetList({ projectId, canChange, search }: NoFileYetListProps) {
  const { data } = useQuery(library.entries(projectId));
  const needle = fold(search.trim());
  const items = (data?.items ?? []).filter(
    (entry) => !needle || fold(referenceText(entry.record)).includes(needle),
  );
  return (
    <ul aria-label="No file yet" className="divide-y">
      {items.map((entry) => (
        <NoFileYetRow key={entry.id} projectId={projectId} entry={entry} canChange={canChange} />
      ))}
    </ul>
  );
}

function NoFileYetRow({
  projectId,
  entry,
  canChange,
}: {
  projectId: string;
  entry: LibraryEntry;
  canChange: boolean;
}) {
  const input = useRef<HTMLInputElement>(null);
  const [busy, setBusy] = useState(false);
  const add = useAddSourceMutation(projectId);
  const remove = useRemoveLibraryEntryMutation(projectId);
  const record = entry.record;
  const who = shortAuthors(record.author) || shortAuthors(record.editor);
  const year = issuedYear(record);

  async function attach(file: File) {
    setBusy(true);
    try {
      const uploaded = await uploadFile(file);
      await add.mutateAsync({ fileId: uploaded.id, libraryEntryId: entry.id });
      toast.success(`Attached "${file.name}"`);
    } catch (error) {
      toast.error(
        error instanceof ApiError
          ? (error.problem?.title ?? 'Could not attach')
          : 'Could not attach',
      );
    } finally {
      setBusy(false);
    }
  }

  return (
    <li className="flex items-center gap-3 py-2">
      <div className="min-w-0 flex-1">
        <p className="truncate text-sm font-medium" title={record.title}>
          {record.title}
        </p>
        <p className="truncate text-xs text-muted-foreground">
          {[who, year, record['container-title'] ?? record.publisher].filter(Boolean).join(' · ')}
        </p>
      </div>
      {canChange ? (
        <>
          <input
            ref={input}
            type="file"
            className="sr-only"
            tabIndex={-1}
            aria-hidden="true"
            onChange={(event) => {
              const chosen = event.target.files?.[0];
              event.target.value = '';
              if (chosen) void attach(chosen);
            }}
          />
          <Tooltip>
            <TooltipTrigger asChild>
              <Button
                variant="ghost"
                size="icon-sm"
                aria-label={`Attach a file to ${record.title}`}
                disabled={busy}
                onClick={() => input.current?.click()}
              >
                {busy ? <Loader2 className="animate-spin" /> : <FileUp />}
              </Button>
            </TooltipTrigger>
            <TooltipContent>Attach a file</TooltipContent>
          </Tooltip>
          <Tooltip>
            <TooltipTrigger asChild>
              <Button
                variant="ghost"
                size="icon-sm"
                aria-label={`Remove ${record.title}`}
                disabled={remove.isPending}
                onClick={() => remove.mutate(entry.id)}
              >
                <Trash2 />
              </Button>
            </TooltipTrigger>
            <TooltipContent>Remove</TooltipContent>
          </Tooltip>
        </>
      ) : null}
    </li>
  );
}
