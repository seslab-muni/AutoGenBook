import { useContext, useMemo, useRef, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { ImageOff, Images, Link2, Search } from 'lucide-react';

import { figureImageUrl, figures as figureQueries, FIGURES_PAGE } from '@/api/queries/figures';
import type { SourceFigure } from '@/api/types';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover';
import { Skeleton } from '@/components/ui/skeleton';
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip';
import { HeaderIconButton } from '@/features/editor/components/header-icon-button';
import { FiguresContext } from '@/features/editor/lib/figure-context';
import { useDebouncedValue } from '@/lib/use-debounced-value';
import { isRebuiltTable } from '@/features/editor/lib/figures';
import { PRINTED_AS_TABLE, TableMark } from '@/features/sources/components/figure-gallery';

interface FigurePickerProps {
  projectId: string;
  /** The section's own sources: their figures are listed first. */
  preferredSourceIds: ReadonlySet<string>;
  /** Why figures cannot be placed now (no editable Write view), or null when they can. */
  disabledReason: string | null;
  /** Places the figure as a paragraph after the current block. */
  onPlace: (figure: SourceFigure) => void;
  /** Puts a reference to the figure at the caret. */
  onReference: (figure: SourceFigure) => void;
  /** Open state, when the caller drives it (the command palette's "Insert figure"). */
  open?: boolean;
  onOpenChange?: (open: boolean) => void;
}

function captionOf(figure: SourceFigure): string {
  return figure.caption.trim() || figure.label || figure.key;
}

/**
 * The editor header's figure picker (issue #187): the project's kept figures, searchable, the
 * section's own sources first. A tile places the figure after the current block; its link button
 * puts a reference to it at the caret. A figure already placed in the book (printed once) shows
 * its number and is only referred to.
 */
export function FigurePicker({
  projectId,
  preferredSourceIds,
  disabledReason,
  onPlace,
  onReference,
  open: openProp,
  onOpenChange,
}: FigurePickerProps) {
  const environment = useContext(FiguresContext);
  const [ownOpen, setOwnOpen] = useState(false);
  const open = openProp ?? ownOpen;
  const setOpen = (next: boolean) => {
    setOwnOpen(next);
    onOpenChange?.(next);
  };
  const [search, setSearch] = useState('');
  const query = useDebouncedValue(search.trim());
  /** An insertion moved focus into the editor: the popover must not take it back to its trigger. */
  const inserted = useRef(false);
  const { data, isPending, isError } = useQuery({
    ...figureQueries.search(projectId, { ...(query ? { q: query } : {}), limit: FIGURES_PAGE }),
    enabled: open,
  });

  const items = useMemo(() => {
    const list = data?.items ?? [];
    const own = list.filter((figure) => preferredSourceIds.has(figure.sourceId));
    const rest = list.filter((figure) => !preferredSourceIds.has(figure.sourceId));
    return [...own, ...rest];
  }, [data, preferredSourceIds]);

  if (disabledReason !== null) {
    return (
      <HeaderIconButton label="Figures" tooltip={disabledReason} disabled>
        <Images />
      </HeaderIconButton>
    );
  }

  const insert = (figure: SourceFigure, reference: boolean) => {
    inserted.current = true;
    setOpen(false);
    if (reference) onReference(figure);
    else onPlace(figure);
  };

  let body: React.ReactNode;
  if (isPending) {
    body = (
      <div className="grid grid-cols-3 gap-2">
        {['a', 'b', 'c', 'd', 'e', 'f'].map((key) => (
          <Skeleton key={key} className="aspect-[4/3] rounded-md" />
        ))}
      </div>
    );
  } else if (isError || items.length === 0) {
    body = (
      <div
        role="status"
        className="flex flex-col items-center gap-1.5 py-8 text-xs text-muted-foreground"
      >
        <ImageOff className="size-5" aria-hidden="true" />
        {isError ? 'Figures could not be loaded' : 'No figures'}
      </div>
    );
  } else {
    body = (
      <ul className="grid grid-cols-3 gap-2" aria-label="Figures">
        {items.map((figure) => {
          const caption = captionOf(figure);
          // Already placed in the book (it is printed once): shown with its number, and the tile
          // refers to it instead of placing it again.
          const number = environment?.numbers.get(figure.key);
          const placed = number !== undefined;
          const label = isRebuiltTable(figure)
            ? (environment?.words.tableLabel ?? 'Table')
            : (environment?.words.label ?? 'Figure');
          return (
            <li key={figure.id} className="group/tile relative">
              <button
                type="button"
                title={caption}
                aria-label={`${placed ? 'Refer to' : 'Place'} ${caption}`}
                aria-description={
                  [
                    placed ? `${label} ${number}` : '',
                    isRebuiltTable(figure) ? PRINTED_AS_TABLE : '',
                  ]
                    .filter(Boolean)
                    .join(', ') || undefined
                }
                onClick={() => insert(figure, placed)}
                className="flex w-full flex-col gap-1 rounded-md border p-1 text-left hover:border-primary/50 hover:bg-muted/40 focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
              >
                <span className="relative">
                  <img
                    src={figureImageUrl(projectId, figure.key, 'thumb')}
                    alt=""
                    loading="lazy"
                    className="aspect-[4/3] w-full rounded-sm bg-white object-contain"
                  />
                  {isRebuiltTable(figure) ? (
                    <TableMark className="absolute right-0.5 bottom-0.5" />
                  ) : null}
                  {number ? (
                    <span
                      title={`${label} ${number}`}
                      className="absolute top-0.5 left-0.5 rounded-sm bg-primary px-1 font-mono text-[10px] text-primary-foreground"
                    >
                      {number}
                    </span>
                  ) : null}
                </span>
                <span className="line-clamp-2 text-[11px] leading-tight text-muted-foreground">
                  {caption}
                </span>
              </button>
              {placed ? null : (
                <Tooltip>
                  <TooltipTrigger asChild>
                    <Button
                      type="button"
                      variant="secondary"
                      size="icon-xs"
                      aria-label={`Refer to ${caption}`}
                      // Shown on hover; always where a finger may be the input (nothing hovers there).
                      className="absolute top-1.5 right-1.5 opacity-0 shadow-xs group-hover/tile:opacity-100 focus-visible:opacity-100 any-pointer-coarse:opacity-100"
                      onClick={() => insert(figure, true)}
                    >
                      <Link2 />
                    </Button>
                  </TooltipTrigger>
                  <TooltipContent>Refer to it here</TooltipContent>
                </Tooltip>
              )}
            </li>
          );
        })}
      </ul>
    );
  }

  return (
    <Popover open={open} onOpenChange={setOpen}>
      <Tooltip>
        <TooltipTrigger asChild>
          <PopoverTrigger asChild>
            <Button type="button" variant="outline" size="icon-sm" aria-label="Figures">
              <Images />
            </Button>
          </PopoverTrigger>
        </TooltipTrigger>
        <TooltipContent>Figures</TooltipContent>
      </Tooltip>
      <PopoverContent
        align="start"
        className="flex max-h-[min(32rem,70vh)] w-[26rem] flex-col gap-2 p-2"
        onCloseAutoFocus={(event) => {
          if (inserted.current) event.preventDefault();
          inserted.current = false;
        }}
      >
        <div className="relative">
          <Search
            className="absolute top-1/2 left-2.5 size-3.5 -translate-y-1/2 text-muted-foreground"
            aria-hidden="true"
          />
          <Input
            value={search}
            onChange={(event) => setSearch(event.target.value)}
            placeholder="Search figures…"
            aria-label="Search figures"
            className="h-8 pl-8 text-xs"
          />
        </div>
        <div className="custom-scrollbar min-h-0 flex-1 overflow-y-auto">{body}</div>
      </PopoverContent>
    </Popover>
  );
}
