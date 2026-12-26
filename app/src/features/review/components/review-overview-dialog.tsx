import { useMemo, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { useNavigate } from '@tanstack/react-router';
import {
  ChevronDown,
  ChevronRight,
  ChevronsDownUp,
  ChevronsUpDown,
  CircleAlert,
  FileDiff,
  FileQuestionMark,
  TriangleAlert,
} from 'lucide-react';

import { outline } from '@/api/queries/outline';
import { review } from '@/api/queries/review';
import type { ReviewOverview } from '@/api/types';
import { Button } from '@/components/ui/button';
import { Skeleton } from '@/components/ui/skeleton';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip';
import { reviewTypeLabel } from '@/features/editor/lib/card-payloads';
import { STATUS_ICON } from '@/features/editor/lib/citation-chip-classes';
import { STATUS_LABEL, type CitationStatus } from '@/features/editor/lib/citation-evidence';
import { useCitationRendering } from '@/features/editor/hooks/use-citation-rendering';
import { useProjectSources } from '@/features/editor/hooks/use-effective-sources';
import {
  CitationLabelContext,
  clusterLabeler,
  useCitationLabels,
} from '@/features/editor/lib/citation-rendering';
import { ReviewTypeBadge } from '@/features/editor/margin/review-type-badge';
import { issueTotals } from '@/features/outline/model';
import {
  buildOverview,
  hasOpenIssues,
  isReviewed,
  overviewRows,
  parentIds,
  sectionCounts,
  type OverviewEntry,
  type OverviewRow,
} from '@/features/review/overview-model';
import { cn } from '@/lib/utils';
import { useUiStore } from '@/stores/ui-store';

function formatPages(pages: number): string {
  return Number.isInteger(pages) ? String(pages) : pages.toFixed(1);
}

function StatCard({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <section className="flex flex-col gap-2 rounded-xl border bg-card px-4 py-3">
      <h3 className="text-xs font-semibold text-muted-foreground">{title}</h3>
      {children}
    </section>
  );
}

type CitationCounts = NonNullable<ReviewOverview['citations']>;

/**
 * Issue #386 (A3b): how far each status can be trusted, as measured on the labelled Czech and
 * English set (docs/ENGINE_REWRITE.md A.9): the share of the pairs shown so that the labels found
 * supported. A citation not auto-checked has no figure.
 */
const MEASURED: Record<CitationStatus, string> = {
  checked: '9 in 10 supported on the labelled set',
  partial: '3 in 10 supported on the labelled set',
  flagged: 'none supported on the labelled set',
  unchecked: 'no measured figure',
};

/** The icon colours of the Citations counts: the chips' amber and red; passed and not checked stay plain. */
const ICON_TONE: Record<CitationStatus, string | undefined> = {
  checked: undefined,
  partial: 'text-warning-text',
  flagged: 'text-destructive-text',
  unchecked: undefined,
};

/** The book's citations by the status their chips show, each with its measured reliability. */
function CitationStats({ counts }: { counts: CitationCounts }) {
  const items: {
    key: string;
    icon: React.ReactNode;
    count: number;
    label: string;
  }[] = (['checked', 'partial', 'flagged', 'unchecked'] as const).map((status) => {
    const Icon = STATUS_ICON[status];
    return {
      key: status,
      // The chips' own colour on the icon, as the issue counts beside it colour theirs.
      icon: <Icon aria-hidden="true" className={ICON_TONE[status]} />,
      count: counts[status],
      label: `${STATUS_LABEL[status]}: ${MEASURED[status]}`,
    };
  });
  items.push({
    key: 'claims',
    icon: <FileQuestionMark aria-hidden="true" />,
    count: counts.unsupportedClaims,
    label: 'Unsupported claims',
  });
  return (
    <ul className="flex flex-wrap items-baseline gap-x-6 gap-y-2" data-citation-stats="">
      {items.map((item) => (
        <li key={item.key} data-citation-stat={item.key}>
          <Tooltip>
            <TooltipTrigger asChild>
              <button
                type="button"
                className="inline-flex items-center gap-1.5 rounded-sm focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none [&_svg]:size-5"
              >
                {item.icon}
                <span aria-hidden="true" className="text-2xl font-bold tabular-nums">
                  {item.count}
                </span>
                <span className="sr-only">{`${item.count}, ${item.label}`}</span>
              </button>
            </TooltipTrigger>
            <TooltipContent>{item.label}</TooltipContent>
          </Tooltip>
        </li>
      ))}
    </ul>
  );
}

function SeverityCount({
  severity,
  count,
  size = 'sm',
}: {
  severity: 'major' | 'minor';
  count: number;
  size?: 'sm' | 'lg';
}) {
  const Icon = severity === 'major' ? TriangleAlert : CircleAlert;
  return (
    <span className="flex items-center gap-1">
      <Icon
        aria-hidden="true"
        className={cn(
          'shrink-0',
          size === 'lg' ? 'size-4' : 'size-3.5',
          severity === 'major' ? 'text-destructive-text' : 'text-warning-text',
        )}
      />
      <span className={cn('tabular-nums', size === 'lg' && 'text-2xl font-bold')}>{count}</span>
      <span className={cn(size === 'lg' ? 'text-sm text-muted-foreground' : 'sr-only')}>
        {severity}
      </span>
    </span>
  );
}

/** What the "First open issue" cell says when it has no issue: only what is not reviewed yet. */
function quietText(entry: OverviewEntry): string {
  if (hasOpenIssues(entry)) return '';
  if (entry.children.length > 0) return entry.reviewed === 0 ? 'Not reviewed' : '';
  if (isReviewed(entry.node)) return '';
  return entry.node.status === 'drafting' ? 'Drafting' : 'Not reviewed';
}

function CountCell({ count, severity }: { count: number; severity: 'major' | 'minor' }) {
  const Icon = severity === 'major' ? TriangleAlert : CircleAlert;
  return (
    <td className="px-3 py-2 text-right">
      <span
        className={cn(
          'inline-flex items-center justify-end gap-1 tabular-nums',
          count > 0 ? 'font-semibold' : 'text-muted-foreground',
        )}
      >
        {count > 0 ? (
          <Icon
            aria-hidden="true"
            className={cn(
              'size-3.5',
              severity === 'major' ? 'text-destructive-text' : 'text-warning-text',
            )}
          />
        ) : null}
        {count}
      </span>
    </td>
  );
}

function SectionRow({
  row,
  onToggle,
  onOpen,
  onChanges,
}: {
  row: OverviewRow;
  onToggle: (nodeId: string) => void;
  onOpen: (nodeId: string) => void;
  /** Opens the section with what the review changed over it. */
  onChanges: (nodeId: string) => void;
}) {
  const { entry, depth, expandable, expanded } = row;
  const { node, firstIssue } = entry;
  const parent = entry.children.length > 0;
  const quiet = quietText(entry);
  const labels = useCitationLabels();
  return (
    // A row as tall as its issue: every cell keeps to the first line.
    <tr className="h-9 border-b align-top last:border-b-0" data-node-id={node.id}>
      <th scope="row" className="px-3 py-1.5 text-left font-normal">
        <div
          className={cn('flex min-h-6 min-w-0 items-center gap-1.5', parent && 'font-semibold')}
          style={{ paddingLeft: depth * 20 }}
        >
          {expandable ? (
            <button
              type="button"
              aria-expanded={expanded}
              aria-label={`${expanded ? 'Collapse' : 'Expand'} ${node.sectionNumber} ${node.title}`}
              className="flex size-6 shrink-0 items-center justify-center rounded-md text-muted-foreground hover:bg-muted hover:text-foreground"
              onClick={() => onToggle(node.id)}
            >
              {expanded ? (
                <ChevronDown className="size-3.5" />
              ) : (
                <ChevronRight className="size-3.5" />
              )}
            </button>
          ) : (
            <span className="w-6 shrink-0" />
          )}
          <span className="shrink-0 font-mono text-xs font-medium text-muted-foreground">
            {node.sectionNumber}
          </span>
          <button
            type="button"
            className="min-w-0 truncate rounded-sm text-left hover:text-primary hover:underline focus-visible:ring-[2px] focus-visible:ring-ring/50 focus-visible:outline-none"
            onClick={() => onOpen(node.id)}
          >
            {node.title}
          </button>
        </div>
      </th>
      <td className="px-3 py-2 text-right font-mono text-xs/5 text-muted-foreground tabular-nums">
        {formatPages(node.targetPages)}
      </td>
      <CountCell count={entry.major} severity="major" />
      <CountCell count={entry.minor} severity="minor" />
      <td className="px-3 py-2 text-right tabular-nums">
        {entry.fixed === null ? (
          <>
            <span aria-hidden="true" className="text-muted-foreground">
              –
            </span>
            <span className="sr-only">No data</span>
          </>
        ) : entry.revised ? (
          <Tooltip>
            <TooltipTrigger asChild>
              <button
                type="button"
                aria-haspopup="dialog"
                className="inline-flex items-center gap-1 rounded-sm hover:text-primary hover:underline focus-visible:ring-[2px] focus-visible:ring-ring/50 focus-visible:outline-none"
                onClick={() => onChanges(node.id)}
              >
                <FileDiff aria-hidden="true" className="size-3.5 text-muted-foreground" />
                {entry.fixed}{' '}
                <span className="sr-only">
                  fixed, what the review changed in {node.sectionNumber} {node.title}
                </span>
              </button>
            </TooltipTrigger>
            <TooltipContent>What the review changed</TooltipContent>
          </Tooltip>
        ) : (
          entry.fixed
        )}
      </td>
      <td className="px-3 py-2">
        {firstIssue ? (
          // Three lines at most, the chip at the start of the first; the whole description (the API
          // cuts it at 280 characters) stays in the text for screen readers and in the tooltip.
          <p className="line-clamp-3 break-words" title={labels(firstIssue.description)}>
            <ReviewTypeBadge type={firstIssue.type} className="mr-1.5 align-top" />{' '}
            {labels(firstIssue.description)}
          </p>
        ) : quiet ? (
          <span className="text-muted-foreground">{quiet}</span>
        ) : null}
      </td>
    </tr>
  );
}

/**
 * The book-wide review (issue #310): how much was reviewed, what is open by severity and by type,
 * and one tree table of chapters > sections > sub-sections with their open issues and the first
 * one of each section. "Open issues" (the default) hides the clean branches; a section's title
 * opens it in the editor.
 */
export function ReviewOverviewDialog({
  projectId,
  projectTitle,
}: {
  projectId: string;
  projectTitle: string;
}) {
  const open = useUiStore((state) => state.activeModal === 'review');
  const closeModal = useUiStore((state) => state.closeModal);
  return (
    <Dialog open={open} onOpenChange={(next) => !next && closeModal()}>
      <DialogContent className="flex h-[calc(100vh-4rem)] flex-col gap-5 overflow-hidden sm:max-w-5xl">
        {open ? <ReviewOverviewBody projectId={projectId} projectTitle={projectTitle} /> : null}
      </DialogContent>
    </Dialog>
  );
}

function ReviewOverviewBody({
  projectId,
  projectTitle,
}: {
  projectId: string;
  projectTitle: string;
}) {
  const closeModal = useUiStore((state) => state.closeModal);
  const navigate = useNavigate();
  // The first issues name their citations as the book's chips do.
  const { sourceNames } = useProjectSources(projectId);
  const { rendering } = useCitationRendering(projectId, '');
  const labelCluster = useMemo(
    () => clusterLabeler(sourceNames, rendering),
    [sourceNames, rendering],
  );
  const { data: outlinePage, isPending: outlinePending } = useQuery(outline.flat(projectId));
  const { data: overview, isPending: overviewPending } = useQuery(review.overview(projectId));
  const flat = useMemo(() => outlinePage?.items ?? [], [outlinePage]);
  const tree = useMemo(() => buildOverview(flat, overview), [flat, overview]);
  const totals = useMemo(() => issueTotals(flat), [flat]);
  const counts = useMemo(() => sectionCounts(tree), [tree]);
  const reviewed = tree.reduce((sum, entry) => sum + entry.reviewed, 0);
  // Only sections whose review carries the numbers count (reviewed before rounds were kept: none).
  const knownFixed = tree.map((entry) => entry.fixed).filter((n): n is number => n !== null);
  const fixed = knownFixed.length > 0 ? knownFixed.reduce((a, b) => a + b, 0) : null;
  const raised = fixed === null ? null : tree.reduce((sum, entry) => sum + (entry.raised ?? 0), 0);
  const parents = useMemo(() => parentIds(tree), [tree]);

  const [showAll, setShowAll] = useState(false);
  // Every chapter starts open; this holds the ones closed.
  const [collapsed, setCollapsed] = useState<ReadonlySet<string>>(new Set());
  const openOnly = !showAll && counts.open > 0;
  const rows = useMemo(
    () =>
      overviewRows(tree, {
        openOnly,
        expanded: new Set(parents.filter((id) => !collapsed.has(id))),
      }),
    [tree, openOnly, parents, collapsed],
  );
  // Every row that can open is open (in this view).
  const allExpanded = rows.every((row) => !row.expandable || row.expanded);
  const types = overview?.types ?? [];
  const widest = Math.max(1, ...types.map((t) => t.major + t.minor));

  function toggle(nodeId: string) {
    setCollapsed((previous) => {
      const next = new Set(previous);
      if (next.has(nodeId)) next.delete(nodeId);
      else next.add(nodeId);
      return next;
    });
  }

  function openSection(nodeId: string, request: { review?: 'changes' } = {}) {
    closeModal();
    void navigate({
      to: '/p/$projectId',
      params: { projectId },
      search: { node: nodeId, ...request },
    });
  }

  const header = (
    <DialogHeader className="flex-row items-baseline gap-3">
      <DialogTitle className="text-xl">Review</DialogTitle>
      <DialogDescription className="truncate">{projectTitle}</DialogDescription>
    </DialogHeader>
  );
  // Both together or nothing: counts from one and first issues from the other must not disagree.
  if (outlinePending || overviewPending) {
    return (
      <>
        {header}
        <div role="status" aria-label="Loading" className="flex flex-1 flex-col gap-4">
          <Skeleton className="h-24 w-full" />
          <Skeleton className="w-full flex-1" />
        </div>
      </>
    );
  }

  return (
    <>
      {header}

      <div
        className={cn(
          'grid grid-cols-1 gap-4',
          fixed !== null ? 'sm:grid-cols-3' : 'sm:grid-cols-2',
        )}
      >
        <StatCard title="Reviewed">
          <p className="flex items-baseline gap-2">
            <span className="text-2xl font-bold tabular-nums">{reviewed}</span>
            <span className="text-sm text-muted-foreground">of {counts.all} sections</span>
          </p>
          <div aria-hidden="true" className="h-1.5 rounded-full bg-muted">
            <div
              className="h-1.5 rounded-full bg-primary"
              style={{ width: `${counts.all ? (reviewed / counts.all) * 100 : 0}%` }}
            />
          </div>
        </StatCard>
        {fixed !== null && raised !== null ? (
          <StatCard title="Fixed by revision">
            <p className="flex items-baseline gap-2">
              <span className="text-2xl font-bold tabular-nums">{fixed}</span>
              <span className="text-sm text-muted-foreground">of {raised} raised</span>
            </p>
            <div aria-hidden="true" className="h-1.5 rounded-full bg-muted">
              <div
                className="h-1.5 rounded-full bg-success"
                style={{ width: `${raised ? (fixed / raised) * 100 : 0}%` }}
              />
            </div>
          </StatCard>
        ) : null}
        <StatCard title="Open issues">
          <p className="flex items-baseline gap-5">
            <SeverityCount severity="major" count={totals.major} size="lg" />
            <SeverityCount severity="minor" count={totals.minor} size="lg" />
          </p>
        </StatCard>
      </div>

      {overview?.citations && Object.values(overview.citations).some((count) => count > 0) ? (
        <StatCard title="Citations">
          <CitationStats counts={overview.citations} />
        </StatCard>
      ) : null}

      {types.length > 0 ? (
        <section aria-labelledby="review-types" className="flex flex-col gap-2">
          <h3 id="review-types" className="text-sm font-semibold">
            Open by type
          </h3>
          {/* As many columns as fit a label and its two counts; a longer label wraps, never cut. */}
          <ul className="grid grid-cols-[repeat(auto-fill,minmax(11rem,1fr))] gap-x-5 gap-y-3">
            {types.map((t) => (
              <li key={t.type} className="flex min-w-0 flex-col justify-between gap-1.5 text-sm">
                <div className="flex items-start gap-2">
                  <span className="min-w-0 flex-1 break-words">{reviewTypeLabel(t.type)}</span>
                  {t.major > 0 ? <SeverityCount severity="major" count={t.major} /> : null}
                  {t.minor > 0 ? <SeverityCount severity="minor" count={t.minor} /> : null}
                </div>
                <div aria-hidden="true" className="flex h-2 gap-0.5 rounded-sm bg-muted">
                  {t.major > 0 ? (
                    <span
                      className="rounded-sm bg-destructive"
                      style={{ width: `${(t.major / widest) * 100}%` }}
                    />
                  ) : null}
                  {t.minor > 0 ? (
                    <span
                      className="rounded-sm border border-warning-text bg-warning"
                      style={{ width: `${(t.minor / widest) * 100}%` }}
                    />
                  ) : null}
                </div>
              </li>
            ))}
          </ul>
        </section>
      ) : null}

      <section aria-labelledby="review-sections" className="flex min-h-0 flex-1 flex-col gap-2">
        <div className="flex items-center gap-2">
          <h3 id="review-sections" className="flex-1 text-sm font-semibold">
            Sections
          </h3>
          <div className="flex gap-0.5 rounded-lg border bg-muted p-0.5">
            {(
              [
                [false, 'Open issues', counts.open],
                [true, 'All', counts.all],
              ] as const
            ).map(([all, label, count]) => (
              <Button
                key={label}
                type="button"
                variant="ghost"
                size="sm"
                aria-pressed={all ? !openOnly : openOnly}
                disabled={!all && counts.open === 0}
                className="h-7 gap-1.5 rounded-md px-2.5 aria-pressed:bg-background aria-pressed:shadow-sm"
                onClick={() => setShowAll(all)}
              >
                {label}
                <span className="font-mono text-xs text-foreground/75">{count}</span>
              </Button>
            ))}
          </div>
          <Tooltip>
            <TooltipTrigger asChild>
              <Button
                type="button"
                variant="outline"
                size="icon-sm"
                aria-label={allExpanded ? 'Collapse all' : 'Expand all'}
                onClick={() => setCollapsed(allExpanded ? new Set(parents) : new Set())}
              >
                {allExpanded ? <ChevronsDownUp /> : <ChevronsUpDown />}
              </Button>
            </TooltipTrigger>
            <TooltipContent>{allExpanded ? 'Collapse all' : 'Expand all'}</TooltipContent>
          </Tooltip>
        </div>
        <div className="custom-scrollbar min-h-0 flex-1 overflow-auto rounded-xl border">
          <table aria-labelledby="review-sections" className="w-full table-fixed text-sm">
            <colgroup>
              <col className="w-[38%]" />
              <col className="w-[8%]" />
              <col className="w-[8%]" />
              <col className="w-[8%]" />
              <col className="w-[8%]" />
              <col />
            </colgroup>
            <thead className="sticky top-0 z-10 bg-muted text-xs text-foreground/80">
              <tr className="h-9 border-b">
                <th scope="col" className="px-3 text-left font-semibold">
                  Section
                </th>
                <th scope="col" className="px-3 text-right font-semibold">
                  Pages
                </th>
                <th scope="col" className="px-3 text-right font-semibold">
                  Major
                </th>
                <th scope="col" className="px-3 text-right font-semibold">
                  Minor
                </th>
                <th scope="col" className="px-3 text-right font-semibold">
                  Fixed
                </th>
                <th scope="col" className="px-3 text-left font-semibold">
                  First open issue
                </th>
              </tr>
            </thead>
            <tbody>
              <CitationLabelContext.Provider value={labelCluster}>
                {rows.map((row) => (
                  <SectionRow
                    key={row.entry.node.id}
                    row={row}
                    onToggle={toggle}
                    onOpen={openSection}
                    onChanges={(nodeId) => openSection(nodeId, { review: 'changes' })}
                  />
                ))}
              </CitationLabelContext.Provider>
            </tbody>
          </table>
        </div>
      </section>
    </>
  );
}
