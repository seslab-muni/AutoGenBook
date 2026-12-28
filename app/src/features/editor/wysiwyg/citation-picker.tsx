import { useContext, useEffect, useId, useMemo, useRef, useState } from 'react';
import { LoaderCircle } from 'lucide-react';

import { Input } from '@/components/ui/input';
import { fold } from '@/lib/text-match';
import { cn } from '@/lib/utils';
import { locatorTerms, sourceMarker } from '@/features/editor/lib/citation-keys';
import { CitationRenderingContext } from '@/features/editor/lib/citation-rendering';

import type { CitationAnchor } from './citation-insert';
import { ACTS_ON_TEXT } from '@/features/editor/lib/acts-on-text';

/** A source the section can cite, as the picker lists and searches it. */
export interface CitableSource {
  kbSourceId: string;
  /** The short reference ("Maglio et al. (2009)") or, without a record, the file name. */
  label: string;
  /** The title, shown under the label. */
  detail: string;
  /** Authors, title, year and file name, lower-cased: what the search matches. */
  search: string;
  /** A slide deck: a number given is a slide, not a page. */
  slides: boolean;
  /** How many pages (slides) the file has: 0 for a file without pages; null when unknown. */
  locatorCount: number | null;
}

export interface CitationRequest extends CitationAnchor {
  resolve: (marker: string | null) => void;
}

const MAX_SHOWN = 8;
const WIDTH = 384;

/**
 * The citation picker (`[@` or Ctrl/Cmd+Alt+K in the Write view): type to search the section's
 * sources by author, title or year, arrows and Enter to choose; the small field takes an optional
 * page (slide). Escape cancels; focus returns to the text either way (the caller focuses it).
 */
export function CitationPicker({
  request,
  sources,
  loading = false,
}: {
  request: CitationRequest;
  sources: readonly CitableSource[];
  /** The section's sources are still loading: they fill the list when they come. */
  loading?: boolean;
}) {
  const [query, setQuery] = useState('');
  const [page, setPage] = useState('');
  const [active, setActive] = useState(0);
  const search = useRef<HTMLInputElement>(null);
  const root = useRef<HTMLDivElement>(null);
  const listId = useId();
  const rangeId = useId();

  const shown = useMemo(() => {
    const terms = fold(query).split(/\s+/).filter(Boolean);
    return sources
      .filter((source) => terms.every((term) => source.search.includes(term)))
      .slice(0, MAX_SHOWN);
  }, [query, sources]);
  const current = shown[Math.min(active, shown.length - 1)];
  const terms = locatorTerms(useContext(CitationRenderingContext).language);
  const number = Number.parseInt(page, 10);
  /** A page (slide) the chosen file does not have: nothing is inserted until it is corrected. */
  const outOfRange = (source: CitableSource | undefined) =>
    page !== '' &&
    (!Number.isInteger(number) ||
      number < 1 ||
      (source?.locatorCount != null && number > source.locatorCount));

  useEffect(() => {
    search.current?.focus();
    // A press anywhere else cancels, like Escape (the typed `[@` stays).
    const onPointerDown = (event: PointerEvent) => {
      if (!root.current?.contains(event.target as Node)) request.resolve(null);
    };
    document.addEventListener('pointerdown', onPointerDown, true);
    return () => document.removeEventListener('pointerdown', onPointerDown, true);
  }, [request]);

  const choose = (source: CitableSource | undefined) => {
    const paged = source?.locatorCount !== 0;
    if (!source || (paged && outOfRange(source))) return;
    const locator =
      paged && Number.isInteger(number) && number > 0
        ? { kind: source.slides ? ('slide' as const) : ('page' as const), number }
        : undefined;
    request.resolve(sourceMarker(source.kbSourceId, locator));
  };

  return (
    <div
      ref={root}
      role="dialog"
      {...ACTS_ON_TEXT}
      aria-label="Cite a source"
      // A press on the picker's own padding keeps the focus where it is (it would cancel otherwise).
      onMouseDown={(event) => {
        if (!(event.target instanceof HTMLInputElement)) event.preventDefault();
      }}
      onBlur={(event) => {
        // Focus leaving the picker (Tab out, a click elsewhere) cancels it.
        if (!root.current?.contains(event.relatedTarget as Node | null)) request.resolve(null);
      }}
      className="fixed z-50 flex flex-col gap-1.5 rounded-md border bg-popover p-2 font-sans text-popover-foreground shadow-md"
      style={{
        width: WIDTH,
        maxWidth: 'calc(100vw - 2rem)',
        left: Math.max(8, Math.min(request.x, window.innerWidth - WIDTH - 8)),
        top: request.y + 8,
      }}
      onKeyDown={(event) => {
        if (event.key === 'Escape') {
          event.preventDefault();
          event.stopPropagation();
          request.resolve(null);
        } else if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
          event.preventDefault();
          const step = event.key === 'ArrowDown' ? 1 : -1;
          setActive((index) => (shown.length ? (index + step + shown.length) % shown.length : 0));
        } else if (event.key === 'Enter') {
          event.preventDefault();
          choose(current);
        }
      }}
    >
      <div className="flex gap-1.5">
        <Input
          ref={search}
          role="combobox"
          aria-label="Source"
          aria-expanded
          aria-controls={listId}
          aria-activedescendant={current ? `${listId}-${current.kbSourceId}` : undefined}
          value={query}
          spellCheck={false}
          className="h-8 flex-1 text-sm"
          onChange={(event) => {
            setQuery(event.target.value);
            setActive(0);
          }}
        />
        <Input
          aria-label={current?.slides ? 'Slide' : 'Page'}
          placeholder={
            current?.locatorCount
              ? `1–${current.locatorCount}`
              : current?.slides
                ? terms.slide
                : terms.page
          }
          aria-describedby={current?.locatorCount ? rangeId : undefined}
          aria-invalid={outOfRange(current) || undefined}
          disabled={current?.locatorCount === 0}
          inputMode="numeric"
          value={current?.locatorCount === 0 ? '' : page}
          className="h-8 w-20 text-sm aria-[invalid=true]:border-destructive"
          onChange={(event) => setPage(event.target.value.replace(/\D/g, ''))}
        />
      </div>
      {current?.locatorCount ? (
        <span id={rangeId} className="sr-only">
          {current.slides ? terms.slide : terms.page} 1–{current.locatorCount}
        </span>
      ) : null}
      {loading && sources.length === 0 ? (
        <div role="status" aria-label="Loading sources" className="flex justify-center py-2">
          <LoaderCircle className="size-4 animate-spin text-muted-foreground" aria-hidden="true" />
        </div>
      ) : null}
      <ul id={listId} role="listbox" aria-label="Sources" className="flex flex-col">
        {shown.map((source) => (
          <li
            key={source.kbSourceId}
            id={`${listId}-${source.kbSourceId}`}
            role="option"
            aria-selected={source === current}
            className={cn(
              'cursor-pointer rounded px-2 py-1 text-sm',
              source === current && 'bg-accent text-accent-foreground',
            )}
            // (mousedown keeps the focus in the search field; click chooses, also a screen reader's)
            onMouseDown={(event) => event.preventDefault()}
            onClick={() => choose(source)}
          >
            <div className="truncate">{source.label}</div>
            {source.detail ? (
              <div className="truncate text-xs text-muted-foreground">{source.detail}</div>
            ) : null}
          </li>
        ))}
      </ul>
    </div>
  );
}
