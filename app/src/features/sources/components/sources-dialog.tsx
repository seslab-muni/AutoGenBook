import { lazy, Suspense, useMemo, useState } from 'react';
import { fold } from '@/lib/text-match';
import { useQuery } from '@tanstack/react-query';
import { ArrowDown, ArrowUp, Database, FileX, LibraryBig, Search, Trash2, X } from 'lucide-react';
import { toast } from 'sonner';

import { library as libraryQueries } from '@/api/queries/library';
import { outline as outlineQueries } from '@/api/queries/outline';
import {
  sources as sourcesQueries,
  useAddSourceMutation,
  useRemoveSourceMutation,
  useSourceJobsPolling,
} from '@/api/queries/sources';
import { useAllPages } from '@/api/queries/use-all-pages';
import { ApiError } from '@/api/client';
import type { Source, SourceType } from '@/api/types';
import { ConfirmDialog } from '@/components/confirm-dialog';
import { EmptyState } from '@/components/empty-state';
import { Button } from '@/components/ui/button';
import { Checkbox } from '@/components/ui/checkbox';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import { Input } from '@/components/ui/input';
import { Skeleton } from '@/components/ui/skeleton';
import { childrenOf } from '@/features/outline/model';
import { nodesBySource } from '@/features/outline/source-scope';
import { AssignToChaptersPopover } from '@/features/sources/components/assign-to-chapters-popover';
import { FigureGallery } from '@/features/sources/components/figure-gallery';
import { ImportLibraryDialog } from '@/features/sources/components/import-library-dialog';
import { NoFileYetList } from '@/features/sources/components/no-file-yet-list';
import { SourceRow } from '@/features/sources/components/source-row';
import { StateIcon } from '@/features/sources/components/source-status-icons';
import { UploadDropzone } from '@/features/sources/components/upload-dropzone';
import { useFigureJobsSettled } from '@/features/sources/hooks/use-figure-jobs-settled';
import { useSourceCitationCounts } from '@/features/sources/hooks/use-source-citation-counts';
import { sourceSearchText } from '@/features/sources/lib/csl';
import { formatBytes, SOURCE_TYPE_LABELS } from '@/features/sources/lib/source-format';
import {
  INDEX_STATE_PRESENTATION,
  indexState,
  needsAttention,
  RECORD_STATE_PRESENTATION,
  recordState,
  type IndexState,
  type StatePresentation,
} from '@/features/sources/lib/source-status';
import { cn } from '@/lib/utils';
import { useUiStore } from '@/stores/ui-store';
import { useProjectAccess } from '@/features/projects/access';

type SortKey = 'name' | 'date' | 'size';
type SortDirection = 'asc' | 'desc';
interface SortState {
  key: SortKey;
  direction: SortDirection;
}

/** The direction a column starts in when first clicked: names A→Z, sizes and dates largest/newest first. */
const DEFAULT_SORT_DIRECTION: Record<SortKey, SortDirection> = {
  name: 'asc',
  date: 'desc',
  size: 'desc',
};

const INDEX_ORDER: IndexState[] = ['indexed', 'processing', 'pending', 'error'];

// The record editor is only needed once a record is opened; it stays out of the dialog's chunk.
const SourceRecordDialog = lazy(() =>
  import('@/features/sources/components/source-record-dialog').then((module) => ({
    default: module.SourceRecordDialog,
  })),
);

function compareSources(a: Source, b: Source, key: SortKey): number {
  if (key === 'name') return a.name.localeCompare(b.name);
  if (key === 'size') return a.sizeBytes - b.sizeBytes;
  return new Date(a.uploadDate).getTime() - new Date(b.uploadDate).getTime();
}

function sortSources(items: Source[], sort: SortState): Source[] {
  const sorted = [...items];
  const sign = sort.direction === 'asc' ? 1 : -1;
  sorted.sort((a, b) => sign * compareSources(a, b, sort.key));
  return sorted;
}

function countBy<K extends string>(items: Source[], keyOf: (source: Source) => K): Map<K, number> {
  const counts = new Map<K, number>();
  for (const item of items) {
    const key = keyOf(item);
    counts.set(key, (counts.get(key) ?? 0) + 1);
  }
  return counts;
}

interface RailFilterProps {
  label: string;
  count: number;
  active: boolean;
  onClick: () => void;
  presentation?: StatePresentation;
}

/** One row of the rail's filter lists — (state icon,) label left, count right. */
function RailFilter({ label, count, active, onClick, presentation }: RailFilterProps) {
  return (
    <button
      type="button"
      aria-pressed={active}
      onClick={onClick}
      className={cn(
        'flex w-full items-center justify-between gap-2 rounded-md px-2.5 py-1.5 text-left text-xs transition-colors',
        active
          ? 'bg-muted font-semibold text-foreground'
          : 'font-medium text-muted-foreground hover:bg-muted/50 hover:text-foreground',
      )}
    >
      <span className="flex min-w-0 items-center gap-2">
        {presentation ? (
          <StateIcon presentation={{ ...presentation, spin: false }} className="size-3.5" />
        ) : null}
        <span className="truncate">{label}</span>
      </span>
      <span className="shrink-0 font-mono text-[11px] text-muted-foreground">{count}</span>
    </button>
  );
}

function RailGroup({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <div className="space-y-0.5">
      <p className="px-2.5 pb-1 text-[11px] font-semibold tracking-[0.06em] text-muted-foreground uppercase">
        {title}
      </p>
      {children}
    </div>
  );
}

interface SortHeaderProps {
  label: string;
  column: SortKey;
  sort: SortState;
  onSort: (column: SortKey) => void;
  align?: 'left' | 'right';
}

function SortHeader({ label, column, sort, onSort, align = 'left' }: SortHeaderProps) {
  const active = sort.key === column;
  const Arrow = sort.direction === 'asc' ? ArrowUp : ArrowDown;
  return (
    <th
      scope="col"
      aria-sort={active ? (sort.direction === 'asc' ? 'ascending' : 'descending') : 'none'}
      className={cn('py-2 pr-3 font-semibold', align === 'right' && 'text-right')}
    >
      <button
        type="button"
        onClick={() => onSort(column)}
        className={cn(
          'inline-flex items-center gap-1 rounded-sm hover:text-foreground',
          active && 'text-foreground',
          align === 'right' && 'flex-row-reverse',
        )}
      >
        {label}
        <Arrow className={cn('size-3', !active && 'invisible')} aria-hidden="true" />
      </button>
    </th>
  );
}

interface SourcesDialogProps {
  projectId: string;
  /** Test seam, forwarded to `UploadDropzone` — see `api/upload.ts`. */
  createXhr?: () => XMLHttpRequest;
}

/**
 * Mounted in the project layout (`p.$projectId.tsx`); `AppHeader`'s Sources action opens it.
 *
 * Near-fullscreen: a fixed rail on the left (upload, then Type/Status filters with counts) and a
 * sticky-header table on the right that shows a dozen-plus sources at once. The earlier 896px
 * version spent its top 40% on the upload zone and toolbar, leaving ~2 rows of cards for
 * projects with 20+ sources.
 */
export function SourcesDialog({ projectId, createXhr }: SourcesDialogProps) {
  const activeModal = useUiStore((state) => state.activeModal);
  const closeModal = useUiStore((state) => state.closeModal);
  const requestedRecordId = useUiStore((state) => state.recordSourceId);
  const closeSourceRecord = useUiStore((state) => state.closeSourceRecord);
  const open = activeModal === 'sources';

  const [search, setSearch] = useState('');
  const [typeFilter, setTypeFilter] = useState<SourceType | 'all'>('all');
  const [indexFilter, setIndexFilter] = useState<IndexState | 'all'>('all');
  const [attentionOnly, setAttentionOnly] = useState(false);
  const [sort, setSort] = useState<SortState>({ key: 'date', direction: 'desc' });
  const [selectedIds, setSelectedIds] = useState<ReadonlySet<string>>(() => new Set());
  const [editingId, setEditingId] = useState<string | null>(null);
  const [detachingSource, setDetachingSource] = useState<Source | null>(null);
  const [bulkDetachOpen, setBulkDetachOpen] = useState(false);
  const [figuresSourceId, setFiguresSourceId] = useState<string | null>(null);
  // Issue #375: the library import, and the imported entries no source is yet.
  const [importOpen, setImportOpen] = useState(false);
  const [noFileOnly, setNoFileOnly] = useState(false);

  const pollJobs = useSourceJobsPolling();
  // Every source, not only the first page: a project can hold more than a page of them.
  const { items: allSources, loading } = useAllPages(
    { ...sourcesQueries.list(projectId), refetchInterval: pollJobs },
    (params) => ({ ...sourcesQueries.list(projectId, params), refetchInterval: pollJobs }),
    open,
  );
  const { data: libraryData } = useQuery({ ...libraryQueries.entries(projectId), enabled: open });
  const noFileCount = libraryData?.items.length ?? 0;
  const showNoFile = noFileOnly && noFileCount > 0;
  const citationCounts = useSourceCitationCounts(projectId);
  // No params: shares the route loader's `outline.flat` cache entry.
  const { data: outlineData } = useQuery({ ...outlineQueries.flat(projectId), enabled: open });
  const flatOutline = useMemo(() => outlineData?.items ?? [], [outlineData]);
  const usedInBySource = useMemo(() => nodesBySource(flatOutline), [flatOutline]);
  const chapters = useMemo(() => childrenOf(null, flatOutline), [flatOutline]);
  // Issue #341: a reviewer or reader browses the sources, changes none.
  const { can } = useProjectAccess();
  const addMutation = useAddSourceMutation(projectId);
  const removeMutation = useRemoveSourceMutation(projectId);

  // The skeleton only until the first rows arrive: a page added later (the list grew past one) loads in place.
  const isPending = loading && allSources.length === 0;
  useFigureJobsSettled(projectId, allSources);
  // Read from the live list, so the gallery's own-work toggle shows the saved value.
  const figuresSource = allSources.find((source) => source.id === figuresSourceId) ?? null;
  const typeCounts = useMemo(() => countBy(allSources, (source) => source.type), [allSources]);
  const indexCounts = useMemo(() => countBy(allSources, indexState), [allSources]);
  const attentionCount = useMemo(
    () => allSources.filter((source) => needsAttention(recordState(source))).length,
    [allSources],
  );
  // Looked up in the live list, so the open editor follows a lookup the list is polling for.
  const editingSource =
    allSources.find((source) => source.id === (editingId ?? requestedRecordId)) ?? null;
  const availableTypes = useMemo(
    () => [...typeCounts.keys()].sort((a, b) => a.localeCompare(b)),
    [typeCounts],
  );
  const totalBytes = useMemo(
    () => allSources.reduce((sum, source) => sum + source.sizeBytes, 0),
    [allSources],
  );

  const filtered = sortSources(
    allSources.filter((source) => {
      const matchesType = typeFilter === 'all' || source.type === typeFilter;
      const matchesIndex = indexFilter === 'all' || indexState(source) === indexFilter;
      const matchesRecord = !attentionOnly || needsAttention(recordState(source));
      const needle = fold(search.trim());
      const matchesSearch = !needle || sourceSearchText(source).includes(needle);
      return matchesType && matchesIndex && matchesRecord && matchesSearch;
    }),
    sort,
  );

  // Selection is only meaningful against sources that still exist (a detach or a filter change
  // must not leave phantom ids counted in "N selected").
  const selectedVisible = filtered.filter((source) => selectedIds.has(source.id));
  const allVisibleSelected = filtered.length > 0 && selectedVisible.length === filtered.length;
  const headerChecked: boolean | 'indeterminate' = allVisibleSelected
    ? true
    : selectedVisible.length > 0
      ? 'indeterminate'
      : false;

  function toggleSort(column: SortKey) {
    setSort((current) =>
      current.key === column
        ? { key: column, direction: current.direction === 'asc' ? 'desc' : 'asc' }
        : { key: column, direction: DEFAULT_SORT_DIRECTION[column] },
    );
  }

  function setSelected(id: string, selected: boolean) {
    setSelectedIds((current) => {
      const next = new Set(current);
      if (selected) next.add(id);
      else next.delete(id);
      return next;
    });
  }

  function toggleAllVisible() {
    setSelectedIds((current) => {
      const next = new Set(current);
      if (allVisibleSelected) filtered.forEach((source) => next.delete(source.id));
      else filtered.forEach((source) => next.add(source.id));
      return next;
    });
  }

  function handleUploaded(file: { id: string; kbEligible: boolean }) {
    if (!file.kbEligible) return;
    addMutation.mutate(
      { fileId: file.id },
      {
        onError: (error) => {
          const title = error instanceof ApiError ? error.problem?.title : undefined;
          toast.error(title ?? 'Could not attach source');
        },
      },
    );
  }

  function handleDetach() {
    if (!detachingSource) return;
    const name = detachingSource.name;
    removeMutation.mutate(detachingSource.id, {
      onSuccess: () => {
        toast.success(`Detached "${name}"`);
        setDetachingSource(null);
        setSelected(detachingSource.id, false);
      },
    });
  }

  async function handleBulkDetach() {
    const targets = selectedVisible;
    const results = await Promise.allSettled(
      targets.map((source) => removeMutation.mutateAsync(source.id)),
    );
    const failed = results.filter((result) => result.status === 'rejected').length;
    const detached = targets.length - failed;
    if (detached > 0) {
      toast.success(`Detached ${detached} ${detached === 1 ? 'source' : 'sources'}`);
    }
    if (failed > 0) {
      toast.error(`Could not detach ${failed} ${failed === 1 ? 'source' : 'sources'}`);
    }
    setSelectedIds(new Set());
    setBulkDetachOpen(false);
  }

  let tableBody: React.ReactNode;
  if (isPending) {
    tableBody = (
      <div className="space-y-2 py-3">
        {['a', 'b', 'c', 'd', 'e', 'f'].map((key) => (
          <Skeleton key={key} className="h-9 w-full rounded-md" />
        ))}
      </div>
    );
  } else if (filtered.length === 0) {
    tableBody = (
      <EmptyState
        icon={Database}
        title={allSources.length === 0 ? 'No sources yet' : 'No matching sources'}
        description={
          allSources.length === 0
            ? "Upload PDFs, DOCX, PPTX, Markdown, text files or pictures to build this project's knowledge base."
            : 'Nothing matches the current search and filters.'
        }
      />
    );
  } else {
    tableBody = (
      <table className="w-full table-fixed border-separate border-spacing-0 text-left">
        <colgroup>
          <col className="w-9" />
          <col className="w-auto" />
          <col className="w-60" />
          <col className="w-20" />
          <col className="w-28" />
          <col className="w-14" />
          <col className="w-28" />
          <col className="w-14" />
          <col className="w-10" />
        </colgroup>
        <thead className="sticky top-0 z-10 bg-background text-[11px] text-muted-foreground">
          <tr className="[&>th]:border-b">
            <th scope="col" className="py-2 pr-1 pl-3">
              {can.sources ? (
                <Checkbox
                  checked={headerChecked}
                  onCheckedChange={toggleAllVisible}
                  aria-label={allVisibleSelected ? 'Deselect all sources' : 'Select all sources'}
                />
              ) : (
                <span className="sr-only">Selection</span>
              )}
            </th>
            <SortHeader label="Source" column="name" sort={sort} onSort={toggleSort} />
            <th scope="col" className="py-2 pr-3 font-semibold">
              Reference
            </th>
            <SortHeader label="Size" column="size" sort={sort} onSort={toggleSort} align="right" />
            <SortHeader label="Uploaded" column="date" sort={sort} onSort={toggleSort} />
            <th scope="col" className="py-2 pr-3 font-semibold">
              Status
            </th>
            <th scope="col" className="py-2 pr-3 font-semibold">
              Used in
            </th>
            <th scope="col" className="py-2 pr-3 text-right font-semibold">
              Cites
            </th>
            <th scope="col" className="py-2 pr-2">
              <span className="sr-only">Actions</span>
            </th>
          </tr>
        </thead>
        <tbody className="[&>tr:last-child>td]:border-b-0 [&>tr>td]:border-b">
          {filtered.map((source) => (
            <SourceRow
              key={source.id}
              source={source}
              citationCount={citationCounts.get(source.kbSourceId) ?? 0}
              usedIn={usedInBySource.get(source.id) ?? []}
              selected={selectedIds.has(source.id)}
              onSelectedChange={(selected) => setSelected(source.id, selected)}
              onEditRecord={() => setEditingId(source.id)}
              onDetach={() => setDetachingSource(source)}
              onOpenFigures={() => setFiguresSourceId(source.id)}
            />
          ))}
        </tbody>
      </table>
    );
  }

  return (
    <>
      <Dialog open={open} onOpenChange={(next) => !next && closeModal()}>
        <DialogContent className="flex h-[calc(100vh-4rem)] flex-row gap-0 overflow-hidden p-0 sm:max-w-[calc(100vw-4rem)]">
          <aside className="custom-scrollbar flex w-64 shrink-0 flex-col gap-5 overflow-y-auto border-r bg-card p-4">
            <DialogHeader className="gap-1">
              <DialogTitle className="flex items-center gap-2 text-base">
                <Database className="size-4" />
                Sources
              </DialogTitle>
              <DialogDescription className="sr-only">
                Files attached to this project as retrieval sources for the RAG knowledge base.
              </DialogDescription>
            </DialogHeader>

            {can.sources ? (
              <div className="flex flex-col gap-2">
                <UploadDropzone
                  compact
                  onUploaded={handleUploaded}
                  {...(createXhr ? { createXhr } : {})}
                />
                <Button variant="outline" size="sm" onClick={() => setImportOpen(true)}>
                  <LibraryBig />
                  Import library
                </Button>
              </div>
            ) : null}

            <RailGroup title="Type">
              <RailFilter
                label="All sources"
                count={allSources.length}
                active={typeFilter === 'all'}
                onClick={() => setTypeFilter('all')}
              />
              {availableTypes.map((type) => (
                <RailFilter
                  key={type}
                  label={SOURCE_TYPE_LABELS[type]}
                  count={typeCounts.get(type) ?? 0}
                  active={typeFilter === type}
                  onClick={() => setTypeFilter(type)}
                />
              ))}
            </RailGroup>

            <RailGroup title="Status">
              <RailFilter
                label="Any status"
                count={allSources.length}
                active={indexFilter === 'all'}
                onClick={() => setIndexFilter('all')}
              />
              {INDEX_ORDER.filter((state) => indexCounts.has(state)).map((state) => (
                <RailFilter
                  key={state}
                  label={INDEX_STATE_PRESENTATION[state].label}
                  presentation={INDEX_STATE_PRESENTATION[state]}
                  count={indexCounts.get(state) ?? 0}
                  active={indexFilter === state}
                  onClick={() => setIndexFilter(state)}
                />
              ))}
            </RailGroup>

            <RailGroup title="Record">
              <RailFilter
                label="Any record"
                count={allSources.length}
                active={!attentionOnly && !showNoFile}
                onClick={() => {
                  setAttentionOnly(false);
                  setNoFileOnly(false);
                }}
              />
              <RailFilter
                label="Needs attention"
                presentation={RECORD_STATE_PRESENTATION.missing}
                count={attentionCount}
                active={attentionOnly && !showNoFile}
                onClick={() => {
                  setAttentionOnly(true);
                  setNoFileOnly(false);
                }}
              />
              {noFileCount > 0 ? (
                <RailFilter
                  label="No file yet"
                  presentation={{
                    label: 'No file yet',
                    icon: FileX,
                    className: 'text-muted-foreground',
                  }}
                  count={noFileCount}
                  active={showNoFile}
                  onClick={() => setNoFileOnly(true)}
                />
              ) : null}
            </RailGroup>

            <p className="mt-auto px-2.5 text-[11px] text-muted-foreground">
              {formatBytes(totalBytes)} across {allSources.length}{' '}
              {allSources.length === 1 ? 'file' : 'files'}
            </p>
          </aside>

          <div className="flex min-w-0 flex-1 flex-col">
            <div className="flex items-center gap-2 px-6 pt-5 pr-14 pb-3">
              <div className="relative w-80 max-w-full">
                <Search className="absolute top-1/2 left-2.5 size-3.5 -translate-y-1/2 text-muted-foreground" />
                <Input
                  value={search}
                  onChange={(event) => setSearch(event.target.value)}
                  placeholder="Search by name, author, or description…"
                  className="h-8 pl-8 text-xs"
                  aria-label="Search sources"
                />
              </div>

              {can.sources && selectedVisible.length > 0 ? (
                <div className="ml-auto flex items-center gap-2">
                  <span className="text-xs text-muted-foreground">
                    {selectedVisible.length} selected
                  </span>
                  <AssignToChaptersPopover
                    projectId={projectId}
                    chapters={chapters}
                    sourceIds={selectedVisible.map((source) => source.id)}
                  />
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    className="text-destructive hover:text-destructive"
                    onClick={() => setBulkDetachOpen(true)}
                  >
                    <Trash2 />
                    Detach
                  </Button>
                  <Button
                    type="button"
                    variant="ghost"
                    size="icon-sm"
                    aria-label="Clear selection"
                    onClick={() => setSelectedIds(new Set())}
                  >
                    <X />
                  </Button>
                </div>
              ) : null}
            </div>

            <div className="custom-scrollbar flex-1 overflow-y-auto px-6">
              {showNoFile ? (
                <NoFileYetList projectId={projectId} canChange={can.sources} search={search} />
              ) : (
                tableBody
              )}
            </div>

            <div className="border-t px-6 py-2.5 text-[11px] text-muted-foreground">
              {showNoFile
                ? `${noFileCount} without a file`
                : `Showing ${filtered.length} of ${allSources.length}`}
            </div>
          </div>
        </DialogContent>
      </Dialog>

      {editingSource ? (
        <Suspense fallback={null}>
          <SourceRecordDialog
            key={editingSource.id}
            projectId={projectId}
            source={editingSource}
            onClose={() => {
              setEditingId(null);
              closeSourceRecord();
            }}
          />
        </Suspense>
      ) : null}

      <ConfirmDialog
        open={detachingSource !== null}
        onOpenChange={(next) => !next && setDetachingSource(null)}
        title={`Detach "${detachingSource?.name}"?`}
        description="This removes the source from the project's knowledge base. The uploaded file stays in storage and can be re-attached later."
        confirmLabel="Detach"
        onConfirm={handleDetach}
      />

      <ConfirmDialog
        open={bulkDetachOpen}
        onOpenChange={setBulkDetachOpen}
        title={`Detach ${selectedVisible.length} ${selectedVisible.length === 1 ? 'source' : 'sources'}?`}
        description="This removes them from the project's knowledge base. The uploaded files stay in storage and can be re-attached later."
        confirmLabel="Detach"
        onConfirm={() => void handleBulkDetach()}
      />

      {can.sources ? (
        <ImportLibraryDialog projectId={projectId} open={importOpen} onOpenChange={setImportOpen} />
      ) : null}

      <FigureGallery
        projectId={projectId}
        source={figuresSource}
        onOpenChange={(next) => !next && setFiguresSourceId(null)}
      />
    </>
  );
}
