import { useEffect, useMemo, useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import {
  AlertTriangle,
  Check,
  Copy,
  Download,
  FileText,
  Images,
  Loader2,
  RefreshCw,
  ScrollText,
} from 'lucide-react';
import { toast } from 'sonner';

import { ApiError } from '@/api/client';
import { altTexts } from '@/api/queries/alt-texts';
import { runKeys } from '@/api/queries/keys';
import { runs as runQueries, useExportRunMutation } from '@/api/queries/runs';
import type { Project, Run, RunArtifact } from '@/api/types';
import { Button } from '@/components/ui/button';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import { EmptyState } from '@/components/empty-state';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select';
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover';
import { Skeleton } from '@/components/ui/skeleton';
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip';
import {
  AltTextAnnouncement,
  AltTextWarning,
} from '@/features/exports/components/alt-text-warning';
import { altTextGap, altTextWarning } from '@/features/exports/lib/alt-text-gap';
import { ArtifactsList } from '@/features/exports/components/artifacts-list';
import { RunCostSummary } from '@/features/exports/components/run-cost-summary';
import { findArtifact } from '@/features/exports/lib/artifacts';
import { fileContentUrl } from '@/features/exports/lib/file-url';
import { useFileText } from '@/features/exports/hooks/use-file-text';
import { CitedMarkdown } from '@/features/exports/components/cited-markdown';
import { withFigureThumbnails } from '@/features/editor/lib/figures';
import { useRunStream } from '@/features/runs/hooks/use-run-stream';
import { RUN_KIND_LABELS } from '@/features/runs/lib/run-format';
import { handleLlmKeyRequired } from '@/features/account/lib/llm-key-error';
import { useUiStore } from '@/stores/ui-store';
import { notAllowedReason, useProjectAccess } from '@/features/projects/access';

/** First N KB of the Markdown artifact shown inline before the "download for the rest" hint. */
const MARKDOWN_PREVIEW_BYTES = 8 * 1024;

type BuildFormat = 'latex' | 'pdf' | 'docx';

const BUILD_ARTIFACT_KIND: Record<BuildFormat, 'tex' | 'pdf' | 'docx'> = {
  latex: 'tex',
  pdf: 'pdf',
  docx: 'docx',
};

const FORMAT_TITLE: Record<BuildFormat, string> = { latex: 'LaTeX', pdf: 'PDF', docx: 'Word' };

/**
 * What an author must know before choosing a format, shown on its card in every state. Word: the
 * citations and the bibliography are rendered text in the project's style, not fields that Word's
 * reference manager, Zotero or Citavi could update (issue #364; the owner asked for this note).
 */
const FORMAT_NOTE: Partial<Record<BuildFormat, string>> = {
  docx: 'Citations and bibliography are static text.',
};

const BUILD_LABEL: Record<BuildFormat, string> = {
  latex: 'Build LaTeX',
  pdf: 'Build PDF',
  docx: 'Build Word',
};

interface ExportDialogProps {
  project: Project;
}

interface PendingBuild {
  format: BuildFormat;
  runId: string;
}

/**
 * `activeModal === 'export'` dialog (issue #22): pick a succeeded base run, then download or
 * build each output format from it. Only one export/build can be in flight at a time (the API
 * allows exactly one active run per project), tracked here as `pendingBuild` rather than per-card
 * state so a 409 from a second click can never leave two cards spinning.
 */
export function ExportDialog({ project }: ExportDialogProps) {
  const activeModal = useUiStore((state) => state.activeModal);
  const closeModal = useUiStore((state) => state.closeModal);
  const openModal = useUiStore((state) => state.openModal);
  const openFigure = useUiStore((state) => state.openFigure);
  const open = activeModal === 'export';
  // Issue #459: the book's pictures whose text alternative nobody confirmed.
  const { data: placed, isPending: placedPending } = useQuery({
    ...altTexts.placed(project.id),
    enabled: open,
    // Without them the dialog still exports: no warning rather than the error view.
    throwOnError: false,
  });
  const pictures = placed?.items.filter((f) => !f.isTable).length ?? 0;
  const unconfirmed = placed?.unconfirmed ?? 0;
  // Issue #480: the sections whose pictures an export prints with their caption as the alt text.
  const altGap = useMemo(() => (placed ? altTextGap(placed.items) : null), [placed]);
  // Opened on one format (the palette's Export): its card's first action takes the focus once the
  // cards are there.
  const exportFormat = useUiStore((state) => state.exportFormat);
  const clearExportFormat = useUiStore((state) => state.clearExportFormat);

  const { data: runsPage, isPending: runsPending } = useQuery({
    ...runQueries.list(project.id, { limit: 50 }),
    enabled: open,
  });
  const succeededRuns = useMemo(
    // An outline proposal (`plan` run, issue #185) and a citation check (issue #386) write no book:
    // nothing to export from them. An export run's files are shown on its base run (issue #236).
    () =>
      (runsPage?.items ?? []).filter(
        (run) =>
          run.status === 'succeeded' &&
          run.kind !== 'plan' &&
          run.kind !== 'export' &&
          run.kind !== 'citation_check',
      ),
    [runsPage],
  );

  const [baseRunId, setBaseRunId] = useState<string | null>(null);
  const [pendingBuild, setPendingBuild] = useState<PendingBuild | null>(null);
  const [conflict, setConflict] = useState<string | null>(null);

  // Reset per-open state (selected base run, in-flight build, error banner) each time the dialog
  // opens, the same "derive from a wasOpen ref" pattern `StartRunDialog` uses instead of an effect.
  const [wasOpen, setWasOpen] = useState(open);
  if (open !== wasOpen) {
    setWasOpen(open);
    if (open) {
      setPendingBuild(null);
      setConflict(null);
    }
  }

  let effectiveBaseRunId: string | null;
  if (baseRunId && succeededRuns.some((run) => run.id === baseRunId)) {
    effectiveBaseRunId = baseRunId;
  } else if (project.lastRunId && succeededRuns.some((run) => run.id === project.lastRunId)) {
    effectiveBaseRunId = project.lastRunId;
  } else {
    effectiveBaseRunId = succeededRuns[0]?.id ?? null;
  }
  const baseRun = succeededRuns.find((run) => run.id === effectiveBaseRunId);

  const { data: baseArtifactsPage } = useQuery({
    ...runQueries.artifacts(effectiveBaseRunId ?? ''),
    enabled: open && effectiveBaseRunId !== null,
  });
  const baseArtifacts = baseArtifactsPage?.items ?? [];

  useEffect(() => {
    if (!open || !exportFormat || !baseArtifactsPage) return;
    const action = document.querySelector<HTMLElement>(
      `[data-testid="export-card-${exportFormat}"] :is(a[href], button:not([disabled]))`,
    );
    // One try, once the cards are there: a later refetch must not move the focus.
    action?.focus();
    clearExportFormat();
  }, [open, exportFormat, baseArtifactsPage, clearExportFormat]);

  // Issue #236: an export run rebuilds the base run's outputs from the text and citation style
  // as they are now, so the newest succeeded one replaces the base run's own files.
  const latestExport = useMemo(
    () =>
      (runsPage?.items ?? [])
        .filter(
          (run) =>
            run.kind === 'export' &&
            run.status === 'succeeded' &&
            run.baseRunId !== null &&
            run.baseRunId === effectiveBaseRunId,
        )
        .sort((a, b) => (b.finishedAt ?? '').localeCompare(a.finishedAt ?? ''))[0],
    [runsPage, effectiveBaseRunId],
  );
  const { data: exportArtifactsPage } = useQuery({
    ...runQueries.artifacts(latestExport?.id ?? ''),
    enabled: open && latestExport !== undefined,
  });
  const exportArtifacts = latestExport ? (exportArtifactsPage?.items ?? []) : [];

  const exportMutation = useExportRunMutation(effectiveBaseRunId ?? '', project.id);
  // Issue #341: everyone downloads what is built; building is a run (`run`).
  const { can, role } = useProjectAccess();
  const buildReason = can.run ? undefined : notAllowedReason(role);

  // Live status of an in-flight build, and its own artifacts once it succeeds (the newly-built
  // tex/pdf shows up there, not in the base run's own artifact list — see `useExportRunMutation`'s
  // note on what it invalidates and `useRunStream`'s `invalidateForDone`, which invalidates the
  // *export* run's artifacts query as soon as its "done" event lands).
  useRunStream(pendingBuild?.runId, project.id);
  const { data: pendingRun } = useQuery({
    ...runQueries.detail(pendingBuild?.runId ?? ''),
    enabled: pendingBuild !== null,
    refetchInterval: (query) => {
      const status = query.state.data?.status;
      return status === undefined || status === 'queued' || status === 'running' ? 400 : false;
    },
  });
  const buildStillActive =
    pendingBuild !== null &&
    (pendingRun === undefined || pendingRun.status === 'queued' || pendingRun.status === 'running');
  const { data: pendingArtifactsPage } = useQuery({
    ...runQueries.artifacts(pendingBuild?.runId ?? ''),
    enabled: pendingBuild !== null,
    // Keeps polling the export run's own artifacts until it lands on a terminal status — the SSE
    // stream's own "done" handler (`useRunStream`'s `invalidateForDone`) would normally trigger
    // this refetch instantly, but that depends on a live connection this dialog doesn't assume.
    refetchInterval: buildStillActive ? 400 : false,
  });
  // The poll above stops the moment the detail poll sees a terminal status, and its last read may
  // predate the run finishing (the two polls race), so read the artifacts once more after that.
  const queryClient = useQueryClient();
  const pendingRunId = pendingBuild?.runId;
  const pendingRunFinished = pendingRun !== undefined && !buildStillActive;
  useEffect(() => {
    if (pendingRunId === undefined || !pendingRunFinished) return;
    void queryClient.invalidateQueries({ queryKey: runKeys.artifacts(pendingRunId) });
  }, [pendingRunId, pendingRunFinished, queryClient]);

  function handleBuild(format: BuildFormat) {
    if (!effectiveBaseRunId) return;
    setConflict(null);
    exportMutation.mutate(
      { format },
      {
        onSuccess: (run: Run) => {
          setPendingBuild({ format, runId: run.id });
          toast.success(`${BUILD_LABEL[format]} started`);
        },
        onError: (error) => {
          if (handleLlmKeyRequired(error)) return;
          if (error instanceof ApiError && error.status === 409) {
            setConflict(error.problem?.detail ?? error.problem?.title ?? 'A run is already active');
            return;
          }
          const problem = error instanceof ApiError ? error.problem : undefined;
          toast.error(
            problem?.detail ?? problem?.title ?? `Could not start ${BUILD_LABEL[format]}`,
          );
        },
      },
    );
  }

  // The newest files of each kind: a build finished while the dialog is open, else the latest
  // export of the base run, else the base run's own.
  const builtNow =
    pendingRun?.status === 'succeeded' && pendingRun.baseRunId === effectiveBaseRunId
      ? (pendingArtifactsPage?.items ?? [])
      : [];
  // Every file of the base run, each replaced by its newer version where an export has one.
  const sourceArtifacts = [
    ...new Map(
      [...baseArtifacts, ...exportArtifacts, ...builtNow].map((artifact) => [
        artifact.relativePath,
        artifact,
      ]),
    ).values(),
  ];
  function artifactOf(kind: RunArtifact['kind']): RunArtifact | undefined {
    return (
      findArtifact(builtNow, kind) ??
      findArtifact(exportArtifacts, kind) ??
      findArtifact(baseArtifacts, kind)
    );
  }

  function builtArtifact(format: BuildFormat): RunArtifact | undefined {
    return artifactOf(BUILD_ARTIFACT_KIND[format]);
  }

  function buildStateFor(format: BuildFormat): { runId: string; run: Run | undefined } | null {
    if (pendingBuild?.format !== format) return null;
    if (pendingRun !== undefined && pendingRun.baseRunId !== effectiveBaseRunId) return null;
    return { runId: pendingBuild.runId, run: pendingRun };
  }

  // The export whose files are shown: a build finished while the dialog is open, else the latest.
  const shownExportId = builtNow.length > 0 ? pendingRun?.id : latestExport?.id;

  const markdownArtifact = artifactOf('markdown');
  const markdownBundle = artifactOf('markdown_bundle');
  const bibArtifact = artifactOf('bib');
  const building =
    exportMutation.isPending ||
    (buildStillActive && (pendingRun === undefined || pendingRun.baseRunId === effectiveBaseRunId));

  let dialogBody: React.ReactNode;
  // Until the figures are read too: their warning (issue #480) must not push the body down later.
  if (runsPending || placedPending) {
    dialogBody = (
      <div className="space-y-2">
        <Skeleton className="h-9 w-full" />
        <Skeleton className="h-32 w-full" />
      </div>
    );
  } else if (succeededRuns.length === 0 || !baseRun) {
    dialogBody = (
      <EmptyState
        icon={FileText}
        title="No succeeded run yet"
        {...(can.run
          ? { description: "Start a full run first — exports build from a run's finished output." }
          : {})}
        action={
          !can.run ? undefined : (
            <Button
              type="button"
              size="sm"
              onClick={() => {
                closeModal();
                openModal('start-run');
              }}
            >
              Start a run
            </Button>
          )
        }
      />
    );
  } else {
    dialogBody = (
      <div className="custom-scrollbar min-h-0 flex-1 space-y-4 overflow-y-auto pr-1">
        {/* Issue #480: only a person's alt text is exported. Review: a role that can confirm. */}
        <AltTextWarning gap={altGap} onReview={can.edit ? openFigure : undefined} />
        <div className="space-y-1.5">
          <label className="text-xs font-semibold text-foreground" htmlFor="export-base-run">
            Base run
          </label>
          <div className="flex items-center gap-2">
            <Select value={baseRun.id} onValueChange={(value) => setBaseRunId(value)}>
              <SelectTrigger id="export-base-run" className="w-full">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {succeededRuns.map((run) => (
                  <SelectItem key={run.id} value={run.id}>
                    {RUN_KIND_LABELS[run.kind]} · {new Date(run.queuedAt).toLocaleString()}
                    {!run.resumable ? ' (not resumable)' : ''}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            {can.run ? (
              <Tooltip>
                <TooltipTrigger asChild>
                  <Button
                    type="button"
                    variant="outline"
                    size="icon"
                    aria-label="Rebuild with the current text"
                    aria-busy={building}
                    disabled={!baseRun.resumable || building}
                    onClick={() => handleBuild('pdf')}
                  >
                    {building ? <Loader2 className="animate-spin" /> : <RefreshCw />}
                  </Button>
                </TooltipTrigger>
                <TooltipContent>Rebuild with the current text</TooltipContent>
              </Tooltip>
            ) : null}
            {shownExportId ? <ExportWarnings runId={shownExportId} /> : null}
          </div>
          <RunCostSummary run={baseRun} className="rounded-lg border bg-muted/30 p-2" />
          {!baseRun.resumable ? (
            <p className="flex items-center gap-1.5 text-[11px] text-warning-text">
              <AlertTriangle className="size-3" />
              This run's work directory is gone — building from it will fail; start a new run.
            </p>
          ) : null}
        </div>

        {conflict ? (
          <div className="flex items-start justify-between gap-2 rounded-lg border border-destructive/30 bg-destructive/5 p-3 text-xs text-destructive">
            <div className="flex items-start gap-2">
              <AlertTriangle className="mt-0.5 size-3.5 shrink-0" />
              <span>{conflict}</span>
            </div>
            {can.run ? (
              <Button
                type="button"
                size="sm"
                variant="outline"
                onClick={() => {
                  closeModal();
                  openModal('start-run');
                }}
              >
                Start a full run
              </Button>
            ) : null}
          </div>
        ) : null}

        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
          <MarkdownCard
            artifact={markdownArtifact}
            bundle={markdownBundle}
            projectId={project.id}
          />
          <BibCard artifact={bibArtifact} />
          <BuildableFormatCard
            format="latex"
            artifact={builtArtifact('latex')}
            buildState={buildStateFor('latex')}
            disabled={!baseRun.resumable || building || !can.run}
            reason={buildReason}
            onBuild={() => handleBuild('latex')}
          />
          <BuildableFormatCard
            format="pdf"
            artifact={builtArtifact('pdf')}
            buildState={buildStateFor('pdf')}
            disabled={!baseRun.resumable || building || !can.run}
            reason={buildReason}
            onBuild={() => handleBuild('pdf')}
          />
          <BuildableFormatCard
            format="docx"
            artifact={builtArtifact('docx')}
            buildState={buildStateFor('docx')}
            disabled={!baseRun.resumable || building || !can.run}
            reason={buildReason}
            onBuild={() => handleBuild('docx')}
          />
        </div>

        <div>
          <h3 className="mb-2 text-xs font-semibold text-foreground">All files</h3>
          <ArtifactsList
            projectId={project.id}
            artifacts={sourceArtifacts}
            emptyMessage="This run has no artifacts yet."
          />
        </div>
      </div>
    );
  }

  return (
    <Dialog open={open} onOpenChange={(next) => !next && closeModal()}>
      <DialogContent
        className="flex max-h-[85vh] flex-col gap-4 overflow-hidden sm:max-w-2xl"
        // The dialog itself takes the focus on opening, not the header's icon (whose tooltip
        // would open and take the first Escape).
        onOpenAutoFocus={(event) => {
          event.preventDefault();
          (event.currentTarget as HTMLElement).focus();
        }}
      >
        <DialogHeader className="flex-row items-center justify-between gap-2 pr-8">
          <DialogTitle>Export</DialogTitle>
          {pictures > 0 ? (
            <Tooltip>
              <TooltipTrigger asChild>
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  aria-label={
                    unconfirmed > 0
                      ? `Figures: ${unconfirmed} unconfirmed`
                      : 'Figures: all confirmed'
                  }
                  onClick={() => openModal('figures')}
                  className="ml-auto gap-1 px-2"
                >
                  <Images />
                  {unconfirmed > 0 ? (
                    <span className="rounded-full bg-warning/15 px-1.5 text-xs font-medium text-warning-text tabular-nums">
                      {unconfirmed}
                    </span>
                  ) : (
                    <Check className="text-success-text" />
                  )}
                </Button>
              </TooltipTrigger>
              <TooltipContent>Text alternatives of the figures</TooltipContent>
            </Tooltip>
          ) : null}
          {/* Issue #384: how the text came to be, and the statement an export can close with. */}
          <Tooltip>
            <TooltipTrigger asChild>
              <Button
                type="button"
                variant="ghost"
                size="icon-sm"
                aria-label="How the text came to be"
                onClick={() => openModal('provenance')}
              >
                <ScrollText />
              </Button>
            </TooltipTrigger>
            <TooltipContent>How the text came to be</TooltipContent>
          </Tooltip>
          <DialogDescription className="sr-only">
            Download the book's files or rebuild them with the current text.
          </DialogDescription>
        </DialogHeader>

        {/* Issue #480: the warning below, announced; mounted with the dialog, filled once shown. */}
        <AltTextAnnouncement
          text={
            altGap && baseRun && !runsPending && !placedPending ? altTextWarning(altGap).full : ''
          }
        />
        {dialogBody}
      </DialogContent>
    </Dialog>
  );
}

/**
 * Issue #466: what the shown export said it left out or could not do (a figure no source has, a
 * source without a record, an outline changed since the base run...): its warnings, behind one
 * icon, so nothing is missing from the files without the author being told where they export.
 */
function ExportWarnings({ runId }: { runId: string }) {
  const { data } = useQuery(runQueries.events(runId, { limit: 1000 }));
  const warnings = (data?.items ?? []).filter((event) => event.level === 'warning');
  if (warnings.length === 0) return null;
  const label = `Warnings of this export: ${warnings.length}`;
  return (
    <Popover>
      <Tooltip>
        <TooltipTrigger asChild>
          <PopoverTrigger asChild>
            <Button
              type="button"
              variant="outline"
              size="sm"
              aria-label={label}
              className="gap-1 px-2 text-warning-text"
            >
              <AlertTriangle />
              <span className="tabular-nums">{warnings.length}</span>
            </Button>
          </PopoverTrigger>
        </TooltipTrigger>
        <TooltipContent>{label}</TooltipContent>
      </Tooltip>
      <PopoverContent align="end" className="w-96 p-0">
        <ul
          aria-label="Warnings of this export"
          className="custom-scrollbar max-h-72 divide-y overflow-y-auto text-xs"
        >
          {warnings.map((event) => (
            <li key={event.seq} className="px-3 py-2">
              {event.message}
            </li>
          ))}
        </ul>
      </PopoverContent>
    </Popover>
  );
}

function FormatCardShell({
  title,
  description,
  note,
  testId,
  children,
}: {
  title: string;
  description?: string;
  /** Present only for a format that has one (`FORMAT_NOTE`). */
  note?: string | undefined;
  testId: string;
  children: React.ReactNode;
}) {
  return (
    <div className="flex flex-col gap-2 rounded-lg border p-3" data-testid={testId}>
      <div>
        <p className="text-xs font-semibold text-foreground">{title}</p>
        {description ? <p className="text-[11px] text-muted-foreground">{description}</p> : null}
        {note ? <p className="text-[11px] text-muted-foreground">{note}</p> : null}
      </div>
      {children}
    </div>
  );
}

/**
 * The Markdown: previewed from the `.md`, downloaded as the bundle (`<name>.zip`: the Markdown with
 * its `figures/` folder) when the run placed figures, else as the `.md` itself.
 */
function MarkdownCard({
  artifact,
  bundle,
  projectId,
}: {
  artifact: RunArtifact | undefined;
  bundle: RunArtifact | undefined;
  projectId: string;
}) {
  const previewQuery = useFileText(artifact?.fileId, {
    maxBytes: MARKDOWN_PREVIEW_BYTES,
    enabled: artifact !== undefined,
  });

  if (!artifact) {
    return (
      <FormatCardShell title="Markdown" testId="export-card-markdown">
        <p className="text-[11px] text-muted-foreground">No Markdown artifact on this run.</p>
      </FormatCardShell>
    );
  }

  const download = bundle ?? artifact;
  return (
    <FormatCardShell title="Markdown" description={download.filename} testId="export-card-markdown">
      <Button type="button" variant="outline" size="sm" asChild>
        <a href={fileContentUrl(download.fileId)} download={download.filename}>
          <Download />
          Download
        </a>
      </Button>
      {/* A scrolling region: keyboard users reach and scroll it too (axe: scrollable-region-focusable). */}
      <div
        tabIndex={0}
        role="region"
        aria-label="Markdown preview"
        className="custom-scrollbar max-h-40 overflow-auto rounded-md border bg-muted/30 p-2 text-[11px] outline-none focus-visible:ring-[3px] focus-visible:ring-ring/50"
      >
        {previewQuery.isPending ? (
          <Skeleton className="h-16 w-full" />
        ) : (
          <CitedMarkdown
            projectId={projectId}
            markdown={withFigureThumbnails(previewQuery.data ?? '', projectId)}
          />
        )}
      </div>
    </FormatCardShell>
  );
}

function BibCard({ artifact }: { artifact: RunArtifact | undefined }) {
  const [copied, setCopied] = useState(false);

  function handleCopy() {
    if (!artifact) return;
    fetch(fileContentUrl(artifact.fileId))
      .then((response) => response.text())
      .then((text) => navigator.clipboard.writeText(text))
      .then(() => {
        setCopied(true);
        setTimeout(() => setCopied(false), 1500);
      })
      .catch(() => toast.error('Could not copy BibTeX to clipboard'));
  }

  if (!artifact) {
    return (
      <FormatCardShell title="BibTeX" testId="export-card-bib">
        <p className="text-[11px] text-muted-foreground">No BibTeX artifact on this run.</p>
      </FormatCardShell>
    );
  }

  return (
    <FormatCardShell title="BibTeX" description={artifact.filename} testId="export-card-bib">
      <div className="flex gap-2">
        <Button type="button" variant="outline" size="sm" asChild>
          <a href={fileContentUrl(artifact.fileId)} download={artifact.filename}>
            <Download />
            Download
          </a>
        </Button>
        <Button type="button" variant="outline" size="sm" onClick={handleCopy}>
          {copied ? <Check className="text-success" /> : <Copy />}
          {copied ? 'Copied' : 'Copy'}
        </Button>
      </div>
    </FormatCardShell>
  );
}

const RUNNING_STATUSES = new Set<Run['status']>(['queued', 'running']);

interface BuildableFormatCardProps {
  format: BuildFormat;
  artifact: RunArtifact | undefined;
  buildState: { runId: string; run: Run | undefined } | null;
  disabled: boolean;
  /** Why the build cannot start for this role (its button's title). */
  reason?: string | undefined;
  onBuild: () => void;
}

function BuildableFormatCard({
  format,
  artifact,
  buildState,
  disabled,
  reason,
  onBuild,
}: BuildableFormatCardProps) {
  const title = FORMAT_TITLE[format];
  const note = FORMAT_NOTE[format];
  const testId = `export-card-${BUILD_ARTIFACT_KIND[format]}`;

  if (
    artifact &&
    !(buildState && (!buildState.run || RUNNING_STATUSES.has(buildState.run.status)))
  ) {
    return (
      <FormatCardShell title={title} description={artifact.filename} note={note} testId={testId}>
        <Button type="button" variant="outline" size="sm" asChild>
          <a href={fileContentUrl(artifact.fileId)} download={artifact.filename}>
            <Download />
            Download
          </a>
        </Button>
      </FormatCardShell>
    );
  }

  if (buildState && (!buildState.run || RUNNING_STATUSES.has(buildState.run.status))) {
    return (
      <FormatCardShell title={title} note={note} testId={testId}>
        <div className="flex items-center gap-2 text-[11px] text-muted-foreground">
          <Loader2 className="size-3.5 animate-spin" />
          Building…
        </div>
      </FormatCardShell>
    );
  }

  if (buildState?.run?.status === 'failed') {
    return (
      <FormatCardShell title={title} note={note} testId={testId}>
        <p className="text-[11px] text-destructive">{buildState.run.error ?? 'Build failed.'}</p>
        <Button
          type="button"
          variant="outline"
          size="sm"
          onClick={onBuild}
          disabled={disabled}
          title={reason}
        >
          Retry
        </Button>
      </FormatCardShell>
    );
  }

  return (
    <FormatCardShell title={title} note={note} testId={testId}>
      <Button
        type="button"
        variant="outline"
        size="sm"
        onClick={onBuild}
        disabled={disabled}
        title={reason}
      >
        {BUILD_LABEL[format]}
      </Button>
    </FormatCardShell>
  );
}
