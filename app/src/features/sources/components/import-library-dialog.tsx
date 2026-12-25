import { useMemo, useRef, useState } from 'react';
import {
  BookPlus,
  CircleCheck,
  CircleHelp,
  FileX,
  LibraryBig,
  ListPlus,
  Upload,
} from 'lucide-react';
import { toast } from 'sonner';

import { ApiError } from '@/api/client';
import {
  usePreviewLibraryMutation,
  useImportLibraryMutation,
  type LibraryFile,
} from '@/api/queries/library';
import type { LibraryPreview, LibraryPreviewEntry, Source } from '@/api/types';
import { Button } from '@/components/ui/button';
import { Checkbox } from '@/components/ui/checkbox';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select';
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip';
import { issuedYear, shortAuthors } from '@/features/sources/lib/csl';
import {
  initialChoices,
  NO_FILE,
  recordsDiffer,
  type LibraryChoice,
} from '@/features/sources/lib/library-import';
import { RECORD_STATE_PRESENTATION } from '@/features/sources/lib/source-status';
import { useProjectSources } from '@/features/editor/hooks/use-project-sources';
import { StateIcon } from '@/features/sources/components/source-status-icons';

const ACCEPT = '.bib,.bibtex,.json,.ris,.txt';

interface ImportLibraryDialogProps {
  projectId: string;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}

/**
 * Issue #375: a Zotero, Citavi or other export (BibTeX, CSL-JSON, RIS) read on the server and
 * matched to the project's sources. The author decides per entry: give the source its record, or
 * list it as "no file yet"; a sure match that fills an empty or unconfirmed record is ticked, a
 * doubtful one or one that would replace a confirmed record is not.
 */
export function ImportLibraryDialog({ projectId, open, onOpenChange }: ImportLibraryDialogProps) {
  const input = useRef<HTMLInputElement>(null);
  const [file, setFile] = useState<LibraryFile | null>(null);
  const [preview, setPreview] = useState<LibraryPreview | null>(null);
  const [choices, setChoices] = useState<Record<number, LibraryChoice>>({});
  const previewMutation = usePreviewLibraryMutation(projectId);
  const importMutation = useImportLibraryMutation(projectId);

  function reset() {
    setFile(null);
    setPreview(null);
    setChoices({});
    previewMutation.reset();
  }

  async function read(chosen: File) {
    const next = { fileName: chosen.name, text: await chosen.text() };
    setFile(next);
    previewMutation.mutate(next, {
      onSuccess: (result) => {
        setPreview(result);
        setChoices(initialChoices(result.entries));
      },
    });
  }

  const ticked = useMemo(
    () => preview?.entries.filter((entry) => choices[entry.index]?.apply) ?? [],
    [preview, choices],
  );
  const taken = useMemo(() => {
    const counts = new Map<string, number>();
    for (const entry of ticked) {
      const target = choices[entry.index]?.target;
      if (target && target !== NO_FILE) counts.set(target, (counts.get(target) ?? 0) + 1);
    }
    return counts;
  }, [ticked, choices]);
  const conflict = [...taken.values()].some((count) => count > 1);

  function submit() {
    if (!file || !preview) return;
    const decisions = ticked.map((entry) => {
      const { target, expectedStatus } = choices[entry.index]!;
      return target === NO_FILE
        ? { index: entry.index }
        : { index: entry.index, sourceId: target, ...(expectedStatus ? { expectedStatus } : {}) };
    });
    importMutation.mutate(
      { file, decisions },
      {
        onSuccess: (result) => {
          toast.success(
            [
              result.updated ? `${result.updated} records` : '',
              result.listed ? `${result.listed} without a file` : '',
            ]
              .filter(Boolean)
              .join(' · ') || 'Nothing changed',
          );
          reset();
          onOpenChange(false);
        },
        onError: (error) => {
          toast.error(
            error instanceof ApiError
              ? (error.problem?.detail ?? error.problem?.title ?? 'Import failed')
              : 'Import failed',
          );
        },
      },
    );
  }

  const readError =
    previewMutation.error instanceof ApiError
      ? (previewMutation.error.problem?.detail ?? previewMutation.error.problem?.title)
      : previewMutation.error
        ? 'The file could not be read'
        : null;

  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        if (!next) reset();
        onOpenChange(next);
      }}
    >
      <DialogContent className="flex max-h-[calc(100vh-4rem)] flex-col gap-3 sm:max-w-5xl">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2">
            <LibraryBig className="size-4" aria-hidden="true" />
            Import library
          </DialogTitle>
          <DialogDescription className="sr-only">
            Read a BibTeX, CSL-JSON or RIS export and match its entries to the project&apos;s
            sources.
          </DialogDescription>
        </DialogHeader>

        <input
          ref={input}
          type="file"
          accept={ACCEPT}
          className="sr-only"
          aria-label="Library file"
          onChange={(event) => {
            const chosen = event.target.files?.[0];
            event.target.value = '';
            if (chosen) void read(chosen);
          }}
        />

        {!preview ? (
          <button
            type="button"
            onClick={() => input.current?.click()}
            disabled={previewMutation.isPending}
            className="flex flex-col items-center justify-center gap-2 rounded-lg border border-dashed px-6 py-12 text-sm text-muted-foreground hover:bg-muted/40 focus-visible:ring-2 focus-visible:ring-ring/50 focus-visible:outline-none"
          >
            <Upload className="size-5" aria-hidden="true" />
            <span className="font-medium text-foreground">
              {previewMutation.isPending ? `Reading ${file?.fileName ?? ''}…` : 'Choose a file'}
            </span>
            <span>.bib · .json · .ris</span>
          </button>
        ) : (
          <PreviewTable
            projectId={projectId}
            preview={preview}
            choices={choices}
            taken={taken}
            onChange={(index, choice) => setChoices((current) => ({ ...current, [index]: choice }))}
          />
        )}
        {readError ? (
          <p role="alert" className="text-sm text-destructive-text">
            {readError}
          </p>
        ) : null}

        {preview ? (
          <DialogFooter className="items-center gap-2 sm:justify-between">
            <span className="text-xs text-muted-foreground">
              {file?.fileName} · {preview.entries.length} entries
              {preview.skipped ? ` · ${preview.skipped} without a title` : ''}
              {preview.unreadable ? ` · ${preview.unreadable} unreadable` : ''}
            </span>
            <div className="flex gap-2">
              <Button variant="ghost" onClick={reset}>
                Another file
              </Button>
              <Button
                onClick={submit}
                disabled={ticked.length === 0 || conflict || importMutation.isPending}
              >
                <BookPlus />
                Import {ticked.length}
              </Button>
            </div>
          </DialogFooter>
        ) : null}
      </DialogContent>
    </Dialog>
  );
}

interface PreviewTableProps {
  projectId: string;
  preview: LibraryPreview;
  choices: Record<number, LibraryChoice>;
  taken: Map<string, number>;
  onChange: (index: number, choice: LibraryChoice) => void;
}

function PreviewTable({ projectId, preview, choices, taken, onChange }: PreviewTableProps) {
  // Every source (the dialog's own list holds the first page only).
  const { sources } = useProjectSources(projectId);
  return (
    <div className="custom-scrollbar min-h-0 flex-1 overflow-y-auto rounded-md border">
      <table className="w-full table-fixed border-separate border-spacing-0 text-left text-xs">
        <colgroup>
          <col className="w-9" />
          <col className="w-auto" />
          <col className="w-8" />
          <col className="w-72" />
        </colgroup>
        <thead className="sticky top-0 z-10 bg-background text-[11px] text-muted-foreground">
          <tr className="[&>th]:border-b">
            <th scope="col" className="py-2 pl-3">
              <span className="sr-only">Import</span>
            </th>
            <th scope="col" className="py-2 pr-3 font-semibold">
              Entry
            </th>
            <th scope="col" className="py-2">
              <span className="sr-only">Match</span>
            </th>
            <th scope="col" className="py-2 pr-3 font-semibold">
              Source
            </th>
          </tr>
        </thead>
        <tbody className="[&>tr:last-child>td]:border-b-0 [&>tr>td]:border-b">
          {preview.entries.map((entry) => (
            <PreviewRow
              key={entry.index}
              entry={entry}
              sources={sources}
              choice={choices[entry.index]!}
              clash={
                (taken.get(choices[entry.index]?.target ?? '') ?? 0) > 1 &&
                choices[entry.index]!.apply
              }
              onChange={(choice) => onChange(entry.index, choice)}
            />
          ))}
        </tbody>
      </table>
    </div>
  );
}

interface PreviewRowProps {
  entry: LibraryPreviewEntry;
  sources: readonly Source[];
  choice: LibraryChoice;
  clash: boolean;
  onChange: (choice: LibraryChoice) => void;
}

function PreviewRow({ entry, sources, choice, clash, onChange }: PreviewRowProps) {
  const record = entry.record;
  const who = shortAuthors(record.author) || shortAuthors(record.editor);
  const year = issuedYear(record);
  const title = record.title;
  const onMatched = choice.target !== NO_FILE && entry.source?.id === choice.target;
  const target = choice.target === NO_FILE ? null : sources.find((s) => s.id === choice.target);
  const same = onMatched && !recordsDiffer(record, entry.source?.bibRecord);
  const status = onMatched ? entry.source?.bibStatus : target?.bibStatus;
  return (
    <tr className={clash ? 'bg-destructive/5' : undefined}>
      <td className="py-1.5 pl-3 align-top">
        <Checkbox
          checked={choice.apply}
          disabled={Boolean(same)}
          onCheckedChange={(checked) => onChange({ ...choice, apply: checked === true })}
          aria-label={`Import ${title}`}
        />
      </td>
      <td className="py-1.5 pr-3 align-top">
        <span className="block truncate font-medium" title={title}>
          {title}
        </span>
        <span className="block truncate text-muted-foreground">
          {[who, year].filter(Boolean).join(' · ') || ' '}
        </span>
      </td>
      <td className="py-1.5 align-top">
        <MatchIcon entry={entry} same={Boolean(same)} />
      </td>
      <td className="py-1.5 pr-3 align-top">
        <div className="flex items-center gap-1.5">
          {status ? (
            <StateIcon
              presentation={RECORD_STATE_PRESENTATION[status]}
              label={RECORD_STATE_PRESENTATION[status].label}
              className="size-3.5"
            />
          ) : (
            <FileX className="size-3.5 shrink-0 text-muted-foreground" aria-hidden="true" />
          )}
          <Select
            value={choice.target}
            onValueChange={(value) => {
              const picked =
                value === entry.source?.id ? entry.source : sources.find((s) => s.id === value);
              onChange({
                target: value,
                apply: true,
                ...(picked ? { expectedStatus: picked.bibStatus } : {}),
              });
            }}
          >
            <SelectTrigger
              size="sm"
              className="h-7 min-w-0 flex-1 text-xs"
              aria-label={`Source for ${title}`}
            >
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value={NO_FILE}>
                <ListPlus aria-hidden="true" />
                {entry.listedEntryId ? 'No file yet (listed)' : 'No file yet'}
              </SelectItem>
              {entry.source && !sources.some((s) => s.id === entry.source?.id) ? (
                <SelectItem value={entry.source.id}>{entry.source.name}</SelectItem>
              ) : null}
              {sources.map((source) => (
                <SelectItem key={source.id} value={source.id}>
                  {source.name}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
      </td>
    </tr>
  );
}

function MatchIcon({ entry, same }: { entry: LibraryPreviewEntry; same: boolean }) {
  // Named from the preview itself, so a source beyond any list page still shows.
  const matched = entry.source;
  if (!entry.match || !matched) return null;
  const how = { doi: 'DOI', isbn: 'ISBN', title: 'title', file_name: 'file name' }[
    entry.match.basis
  ];
  const label = same
    ? `Same record as ${matched.name}`
    : entry.match.sure
      ? `${matched.name}, by ${how}`
      : `Maybe ${matched.name}, by ${how}`;
  const Icon = entry.match.sure ? CircleCheck : CircleHelp;
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <span
          role="img"
          tabIndex={0}
          aria-label={label}
          className="inline-flex rounded-sm focus-visible:ring-2 focus-visible:ring-ring/50 focus-visible:outline-none"
        >
          <Icon
            className={
              entry.match.sure ? 'size-3.5 text-success-text' : 'size-3.5 text-warning-text'
            }
            aria-hidden="true"
          />
        </span>
      </TooltipTrigger>
      <TooltipContent>{label}</TooltipContent>
    </Tooltip>
  );
}
