import { useEffect, useRef, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import {
  ChevronLeft,
  ChevronRight,
  Eye,
  EyeOff,
  ImageOff,
  Images,
  LayoutGrid,
  Table2,
  UserPen,
} from 'lucide-react';

import {
  figureImageUrl,
  figures as figureQueries,
  useUpdateFigureMutation,
} from '@/api/queries/figures';
import { useUpdateSourceMutation } from '@/api/queries/sources';
import type { Source, SourceFigure } from '@/api/types';
import { Button } from '@/components/ui/button';
import { Dialog, DialogContent, DialogHeader, DialogTitle } from '@/components/ui/dialog';
import { Skeleton } from '@/components/ui/skeleton';
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip';
import { FigureTable } from '@/features/editor/components/figure-view';
import { isRebuiltTable } from '@/features/editor/lib/figures';
import { FigureCaptionField } from '@/features/sources/components/figure-caption-field';
import { mining } from '@/features/sources/hooks/use-figure-jobs-settled';
import { cn } from '@/lib/utils';
import { useProjectAccess } from '@/features/projects/access';

/** Why the miner set a figure aside (`SourceFigure.excludeReason`, other than the user's own). */
const AUTO_REASONS: Record<string, string> = {
  repeated: 'Repeats on many pages',
  duplicate: 'Duplicate',
  blank: 'Blank',
  decorative: 'Decorative',
  small: 'Too small',
};

function isAutoExcluded(figure: SourceFigure): boolean {
  return figure.excluded && !!figure.excludeReason && figure.excludeReason !== 'user';
}

function describeFigure(figure: SourceFigure): string {
  return figure.caption.trim() || figure.label || figure.key;
}

interface IconToggleProps {
  label: string;
  pressed?: boolean;
  disabled?: boolean;
  onClick: () => void;
  className?: string | undefined;
  children: React.ReactNode;
}

function IconAction({ label, pressed, disabled, onClick, className, children }: IconToggleProps) {
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <Button
          type="button"
          variant="ghost"
          size="icon-xs"
          aria-label={label}
          aria-pressed={pressed}
          disabled={disabled}
          className={className}
          onClick={onClick}
        >
          {children}
        </Button>
      </TooltipTrigger>
      <TooltipContent>{label}</TooltipContent>
    </Tooltip>
  );
}

function ExcludeToggle({
  projectId,
  figure,
  className,
}: {
  projectId: string;
  figure: SourceFigure;
  className?: string;
}) {
  const mutation = useUpdateFigureMutation(projectId, figure.sourceId);
  // A role that may not change sources sees whether a figure is excluded, not a toggle.
  const { can } = useProjectAccess();
  if (!can.sources) return null;
  return (
    <IconAction
      label={figure.excluded ? 'Include' : 'Exclude'}
      disabled={mutation.isPending}
      className={className}
      onClick={() => mutation.mutate({ figureId: figure.id, body: { excluded: !figure.excluded } })}
    >
      {figure.excluded ? <EyeOff /> : <Eye />}
    </IconAction>
  );
}

function FigureTile({
  projectId,
  figure,
  onOpen,
}: {
  projectId: string;
  figure: SourceFigure;
  onOpen: () => void;
}) {
  const reason = isAutoExcluded(figure) ? AUTO_REASONS[figure.excludeReason ?? ''] : undefined;
  return (
    <li
      data-figure-tile={figure.id}
      data-excluded={figure.excluded || undefined}
      className="flex flex-col gap-1.5 rounded-lg border bg-card p-1.5 data-excluded:border-dashed"
    >
      <div className="relative">
        <button
          type="button"
          aria-label={`Open ${describeFigure(figure)}`}
          title={reason}
          onClick={onOpen}
          className="block w-full cursor-zoom-in rounded-md focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
        >
          <img
            src={figureImageUrl(projectId, figure.key, 'thumb')}
            alt=""
            loading="lazy"
            className={cn(
              'aspect-[4/3] w-full rounded-md bg-white object-contain',
              figure.excluded && 'opacity-40 grayscale',
            )}
          />
        </button>
        <ExcludeToggle
          projectId={projectId}
          figure={figure}
          className="absolute top-1 right-1 bg-background/80 shadow-xs hover:bg-background"
        />
        {isRebuiltTable(figure) && !figure.excluded ? (
          <TableMark className="absolute top-1 left-1" />
        ) : null}
      </div>
      <FigureCaptionField projectId={projectId} sourceId={figure.sourceId} figure={figure} />
    </li>
  );
}

function FigureViewer({
  projectId,
  figure,
  position,
  count,
  onMove,
  onClose,
}: {
  projectId: string;
  figure: SourceFigure;
  position: number;
  count: number;
  onMove: (delta: number) => void;
  onClose: () => void;
}) {
  const root = useRef<HTMLDivElement>(null);
  // The tile that opened the view is gone: focus the view, so the arrow keys work at once.
  useEffect(() => root.current?.focus(), []);
  return (
    <div
      ref={root}
      tabIndex={-1}
      aria-label={describeFigure(figure)}
      role="group"
      className="flex min-h-0 flex-1 flex-col gap-3 outline-none"
    >
      <div className="flex items-center gap-1">
        <IconAction label="All figures" onClick={onClose}>
          <LayoutGrid />
        </IconAction>
        <IconAction label="Previous figure" disabled={position === 0} onClick={() => onMove(-1)}>
          <ChevronLeft />
        </IconAction>
        <IconAction label="Next figure" disabled={position === count - 1} onClick={() => onMove(1)}>
          <ChevronRight />
        </IconAction>
        <span className="font-mono text-[11px] text-muted-foreground" aria-live="polite">
          {position + 1}/{count}
        </span>
        <ExcludeToggle projectId={projectId} figure={figure} className="ml-auto" />
      </div>
      <img
        key={figure.key}
        src={figureImageUrl(projectId, figure.key, 'full')}
        alt={describeFigure(figure)}
        className={cn(
          'min-h-0 w-full flex-1 rounded-md border bg-white object-contain',
          figure.excluded && 'opacity-50',
        )}
      />
      {isRebuiltTable(figure) ? (
        // The book prints these cells, not the picture: shown under it to compare.
        <div
          // A wide table scrolls: focusable so the keyboard can scroll it too.
          tabIndex={0}
          className="flex max-h-[40%] min-h-0 gap-2 overflow-auto rounded-md border p-2"
        >
          <TableMark />
          <FigureTable rows={figure.table ?? []} compact />
        </div>
      ) : null}
      <FigureCaptionField
        key={figure.id}
        projectId={projectId}
        sourceId={figure.sourceId}
        figure={figure}
        rows={3}
        className="text-sm"
      />
    </div>
  );
}

interface FigureGalleryProps {
  projectId: string;
  /** The source whose figures are shown; `null` closes the gallery. */
  source: Source | null;
  onOpenChange: (open: boolean) => void;
}

/**
 * The figures mined from one source (issue #187): a grid of thumbnails whose captions are edited in
 * place and which are excluded from (or brought back into) the generated text one by one. Figures
 * the miner set aside are folded away; a figure opens large, with arrow keys to move through them.
 * The "own work" toggle drops the source credit from every figure of the source.
 */
export function FigureGallery({ projectId, source, onOpenChange }: FigureGalleryProps) {
  const [viewingId, setViewingId] = useState<string | null>(null);
  /** The figure whose tile takes focus back when the large view closes. */
  const returnTo = useRef<string | null>(null);
  const content = useRef<HTMLDivElement>(null);
  const closeViewer = () => {
    returnTo.current = viewingId;
    setViewingId(null);
  };
  useEffect(() => {
    if (viewingId !== null || returnTo.current === null) return;
    const tile = content.current?.querySelector(`[data-figure-tile="${returnTo.current}"] button`);
    returnTo.current = null;
    if (tile instanceof HTMLElement) tile.focus();
  }, [viewingId]);
  const [showAuto, setShowAuto] = useState(false);
  const sourceId = source?.id ?? '';
  const { data, isPending, isError } = useQuery({
    ...figureQueries.ofSource(projectId, sourceId),
    enabled: source !== null,
    // While its source is still being mined the figures come in: poll until the job ends.
    refetchInterval: source !== null && mining(source) ? 3000 : false,
  });
  const updateSource = useUpdateSourceMutation(projectId, sourceId);

  const all = data ?? [];
  const main = all.filter((figure) => !isAutoExcluded(figure));
  const auto = all.filter(isAutoExcluded);
  const visible = showAuto ? [...main, ...auto] : main;
  const viewingIndex = visible.findIndex((figure) => figure.id === viewingId);
  const viewing = viewingIndex >= 0 ? visible[viewingIndex] : undefined;
  const ownWork = source?.ownWork ?? false;
  const { can } = useProjectAccess();

  const close = (open: boolean) => {
    if (!open) {
      setViewingId(null);
      setShowAuto(false);
    }
    onOpenChange(open);
  };

  const grid = (figures: SourceFigure[]) => (
    <ul className="grid grid-cols-[repeat(auto-fill,minmax(11rem,1fr))] gap-3">
      {figures.map((figure) => (
        <FigureTile
          key={figure.id}
          projectId={projectId}
          figure={figure}
          onOpen={() => setViewingId(figure.id)}
        />
      ))}
    </ul>
  );

  let body: React.ReactNode;
  if (isPending) {
    body = (
      <div className="grid grid-cols-[repeat(auto-fill,minmax(11rem,1fr))] gap-3">
        {['a', 'b', 'c', 'd'].map((key) => (
          <Skeleton key={key} className="aspect-[4/3] rounded-lg" />
        ))}
      </div>
    );
  } else if (isError || all.length === 0) {
    body = (
      <div
        role="status"
        className="flex flex-col items-center gap-2 py-16 text-sm text-muted-foreground"
      >
        <ImageOff className="size-6" aria-hidden="true" />
        {isError ? 'Figures could not be loaded' : 'No figures'}
      </div>
    );
  } else if (viewing) {
    body = (
      <FigureViewer
        projectId={projectId}
        figure={viewing}
        position={viewingIndex}
        count={visible.length}
        onMove={(delta) => {
          const next = visible[viewingIndex + delta];
          if (next) setViewingId(next.id);
        }}
        onClose={closeViewer}
      />
    );
  } else {
    body = (
      <div className="space-y-4">
        {main.length > 0 ? grid(main) : null}
        {auto.length > 0 ? (
          <div className="space-y-3">
            <Button
              type="button"
              variant="ghost"
              size="sm"
              aria-expanded={showAuto}
              aria-label={`Set aside automatically: ${auto.length}`}
              className="gap-1.5 text-muted-foreground"
              onClick={() => setShowAuto((shown) => !shown)}
            >
              <ChevronRight
                className={cn('transition-transform', showAuto && 'rotate-90')}
                aria-hidden="true"
              />
              <EyeOff aria-hidden="true" />
              <span className="font-mono text-xs">{auto.length}</span>
            </Button>
            {showAuto ? grid(auto) : null}
          </div>
        ) : null}
      </div>
    );
  }

  return (
    <Dialog open={source !== null} onOpenChange={close}>
      <DialogContent
        ref={content}
        className="flex h-[calc(100vh-6rem)] flex-col gap-3 sm:max-w-[min(calc(100vw-6rem),72rem)]"
        onKeyDown={(event) => {
          if (!viewing || (event.target as HTMLElement).closest('textarea, input')) return;
          const delta = event.key === 'ArrowLeft' ? -1 : event.key === 'ArrowRight' ? 1 : 0;
          const next = visible[viewingIndex + delta];
          if (delta !== 0 && next) {
            event.preventDefault();
            setViewingId(next.id);
          }
        }}
        onEscapeKeyDown={(event) => {
          // Escape in the large view goes back to the grid first.
          if (viewing) {
            event.preventDefault();
            closeViewer();
          }
        }}
      >
        <DialogHeader className="flex-row items-center gap-2 pr-8">
          <Images className="size-4 shrink-0 text-muted-foreground" aria-hidden="true" />
          <DialogTitle className="min-w-0 truncate text-base" title={source?.name}>
            {source?.name}
          </DialogTitle>
          {can.sources ? (
            <Tooltip>
              <TooltipTrigger asChild>
                <Button
                  type="button"
                  variant={ownWork ? 'secondary' : 'ghost'}
                  size="icon-sm"
                  aria-label="Own work"
                  aria-pressed={ownWork}
                  disabled={updateSource.isPending || source === null}
                  className="ml-auto shrink-0"
                  onClick={() => updateSource.mutate({ ownWork: !ownWork })}
                >
                  <UserPen />
                </Button>
              </TooltipTrigger>
              <TooltipContent>
                {ownWork ? 'Own work: figures are not credited' : 'Own work'}
              </TooltipContent>
            </Tooltip>
          ) : null}
        </DialogHeader>
        <div className="custom-scrollbar flex min-h-0 flex-1 flex-col overflow-y-auto pr-1">
          {body}
        </div>
      </DialogContent>
    </Dialog>
  );
}

/** Marks a table picture the book prints as a rebuilt table. */
export function TableMark({ className }: { className?: string }) {
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <span
          role="img"
          aria-label={PRINTED_AS_TABLE}
          className={cn(
            'inline-flex size-5 shrink-0 items-center justify-center rounded-sm bg-background/80 text-foreground shadow-xs',
            className,
          )}
        >
          <Table2 className="size-3.5" aria-hidden="true" />
        </span>
      </TooltipTrigger>
      <TooltipContent>{PRINTED_AS_TABLE}</TooltipContent>
    </Tooltip>
  );
}

export const PRINTED_AS_TABLE = 'Printed as a table';
