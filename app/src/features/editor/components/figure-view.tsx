import { useContext, useState } from 'react';
import { ImageOff, Pencil } from 'lucide-react';

import { figureImageUrl } from '@/api/queries/figures';
import type { Source, SourceFigure } from '@/api/types';
import { Button } from '@/components/ui/button';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import { HoverCard, HoverCardContent, HoverCardTrigger } from '@/components/ui/hover-card';
import { Skeleton } from '@/components/ui/skeleton';
import { CitationChip } from '@/features/editor/components/citation-chip';
import { CitationStatusContext } from '@/features/editor/lib/citation-evidence';
import {
  FigureEditContext,
  figureElementId,
  FiguresContext,
} from '@/features/editor/lib/figure-context';
import {
  isRebuiltTable,
  printedCaption,
  referenceText,
  type ReferenceForm,
} from '@/features/editor/lib/figures';
import type { RagCitation } from '@/features/editor/lib/rag-citation';
import { useProjectAccess } from '@/features/projects/access';
import { keyboardActedLast } from '@/lib/input-modality';
import { cn } from '@/lib/utils';
import { usePeekBlocked } from '@/stores/text-surface-store';

/**
 * Figures in rendered section Markdown (issue #187): `remarkFigures` marks placements, inline
 * `fig:` images and `[fig:key]` references; these components draw them from the project's figures
 * (`FiguresContext`, provided by the manuscript sheet), numbered and labelled as the assembled book
 * prints them. Without the context (an artifact preview) every figure is drawn as missing.
 */

/** The source offsets `rehypeAnchorSource` tags opaque elements with (selection mapping, highlights). */
export interface SourceTags {
  'data-src-start'?: number | undefined;
  'data-src-end'?: number | undefined;
  'data-src-opaque'?: boolean | undefined;
  'data-anchor-ids'?: string | undefined;
  'data-anchor-kind'?: string | undefined;
  className?: string | undefined;
}

/** The printed caption without its final full stop (an image's alternative text). */
function captionText(written: string, figure: SourceFigure): string {
  return printedCaption(written, figure.caption, figure.label).replace(/\.$/, '');
}

/**
 * The cite key of a figure's credit, as the engine writes it (`engine.figures.types.make_credit_key`,
 * the citation seam `source_marker`): the source at the figure's page or slide, else the source
 * as a whole. The API's citation rendering (`useCitationRendering`) renders it in the project's style.
 */
function creditKey(figure: SourceFigure, source: Source): string {
  const base = `kb_${source.kbSourceId}`;
  if (figure.number == null) return base;
  if (figure.locator === 'page') return `${base}_page_${figure.number}`;
  if (figure.locator === 'slide') return `${base}_slide_${figure.number}`;
  return base;
}

const NO_CITATIONS: ReadonlyMap<string, RagCitation> = new Map();

/** A rebuilt table's cells, header row first, as the book prints them. */
export function FigureTable({
  rows,
  compact = false,
  labelledBy,
}: {
  rows: string[][];
  compact?: boolean;
  /** The id of the caption that names the table. */
  labelledBy?: string;
}) {
  const [header = [], ...body] = rows;
  const cell = compact ? 'px-1.5 py-0.5' : 'px-2 py-1';
  return (
    // A wide table scrolls: a named, focusable region so the keyboard can scroll it too.
    <div
      className="max-w-full overflow-x-auto"
      {...(compact ? {} : { tabIndex: 0, role: 'region', 'aria-labelledby': labelledBy })}
    >
      <table
        aria-labelledby={labelledBy}
        className={cn('border-collapse text-left', compact ? 'text-[11px]' : 'text-sm')}
      >
        <thead>
          <tr>
            {header.map((text, index) => (
              <th key={index} scope="col" className={cn('border-b-2 font-semibold', cell)}>
                {text}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {body.map((row, rowIndex) => (
            <tr key={rowIndex} className="border-b last:border-b-0">
              {row.map((text, index) => (
                <td key={index} className={cn('align-top', cell)}>
                  {text}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

interface FigureBlockProps {
  figureKey: string;
  /** The caption written in the placement (`![caption](...)`); the figure's own when empty. */
  caption: string;
  /** An earlier placement of the figure in the same text: this one is not printed. */
  repeated?: boolean;
  tags: SourceTags;
}

/** A placed figure: the picture, "<label> <number>: <caption>." and the source credit. */
/**
 * Issue #459: the picture's text alternative as an export prints it - a confirmed one only; the
 * authors (who check the drafts) see a draft too. Empty: the caption stands in.
 */
function altFor(figure: SourceFigure, author: boolean): string {
  const text = figure.altText?.trim() ?? '';
  return figure.altState === 'confirmed' || author ? text : '';
}

export function FigureBlock({ figureKey, caption, repeated = false, tags }: FigureBlockProps) {
  const { can } = useProjectAccess();
  const environment = useContext(FiguresContext);
  const edit = useContext(FigureEditContext);
  const [zoomed, setZoomed] = useState(false);
  const figure = environment?.figures.get(figureKey);
  const number = environment?.numbers.get(figureKey);
  const { className, ...dataTags } = tags;
  // The figure is printed once, at its first placement in the book: a placement after an earlier
  // one in this text, or of a figure printed in another section, is dropped by the assembly.
  const placedIn = environment?.placedIn.get(figureKey);
  const dropped =
    repeated ||
    (edit?.repeated ?? false) ||
    (placedIn !== undefined && placedIn !== environment?.nodeId);

  if (!environment || !figure || number === undefined) {
    if (environment?.loading) {
      return (
        <figure {...dataTags} className={cn('my-4', className)} aria-busy="true">
          <Skeleton className="mx-auto h-48 w-2/3 rounded-md" />
        </figure>
      );
    }
    return (
      <figure
        {...dataTags}
        id={figureElementId(figureKey)}
        role="img"
        aria-label={`Missing figure: ${caption.trim() || figureKey}`}
        title={figureKey}
        className={cn(
          'my-4 flex flex-col items-center gap-1.5 rounded-md border border-dashed px-4 py-6 font-sans text-muted-foreground',
          className,
        )}
      >
        <ImageOff className="size-6" aria-hidden="true" />
        {caption.trim() ? (
          <span aria-hidden="true" className="text-center text-xs">
            {caption}
          </span>
        ) : null}
      </figure>
    );
  }

  const { words, projectId } = environment;
  const text = captionText(caption, figure);
  const alt = altFor(figure, can.edit) || text;
  const table = isRebuiltTable(figure);
  const title = `${table ? words.tableLabel : words.label} ${number}`;

  if (dropped) {
    // Not printed: no number, and no id of its own (the printed placement has it).
    return (
      <figure
        {...dataTags}
        aria-label={`Placed again, printed as ${title}`}
        title={title}
        className={cn('my-5 flex flex-col items-center gap-2 opacity-50 grayscale', className)}
      >
        <img
          src={figureImageUrl(projectId, figureKey, 'thumb')}
          alt=""
          loading="lazy"
          className="max-h-40 max-w-full rounded-md border border-dashed bg-white object-contain"
        />
        {text ? (
          <figcaption className="text-center text-sm text-muted-foreground line-through">
            {text}.
          </figcaption>
        ) : null}
      </figure>
    );
  }
  const source = environment.sources.get(figure.sourceId);
  const credit =
    source && !source.ownWork ? (
      <>
        {' '}
        {words.source}{' '}
        {/* The figure's credit, not a citation of the text: no check applies to it (issue #367). */}
        <CitationStatusContext.Provider value={null}>
          <CitationChip
            signature={creditKey(figure, source)}
            citationsById={NO_CITATIONS}
            sourceNames={new Map([[source.kbSourceId, source.name]])}
            onClick={undefined}
          />
        </CitationStatusContext.Provider>
      </>
    ) : null;
  const picture = (
    <img
      src={figureImageUrl(projectId, figureKey, 'thumb')}
      alt={alt}
      loading="lazy"
      className="max-h-80 max-w-full rounded-md border bg-white object-contain"
    />
  );

  const captionId = `${figureElementId(figureKey)}-caption`;
  const figcaption = (
    <figcaption
      id={captionId}
      className="max-w-prose text-center text-sm leading-snug text-muted-foreground"
    >
      <span className="font-semibold text-foreground">
        {title}
        {text ? ':' : ''}
      </span>
      {text ? ` ${text}.` : ''}
      {credit}
      {edit ? (
        <Button
          type="button"
          variant="ghost"
          size="icon-xs"
          aria-label="Edit caption"
          title="Edit caption"
          // Shown on hover; always where a finger may be the input (nothing hovers there).
          className="ml-1 align-middle opacity-0 group-hover/figure:opacity-100 focus-visible:opacity-100 any-pointer-coarse:opacity-100"
          onClick={(event) => edit.editCaption(event.currentTarget)}
        >
          <Pencil />
        </Button>
      ) : null}
    </figcaption>
  );
  if (table) {
    // A rebuilt table: its caption above it, as the book prints it; the cells are not editable.
    return (
      <figure
        {...dataTags}
        id={figureElementId(figureKey)}
        className={cn('group/figure my-5 flex flex-col items-center gap-2', className)}
      >
        {figcaption}
        <FigureTable rows={figure.table ?? []} labelledBy={captionId} />
      </figure>
    );
  }

  return (
    <figure
      {...dataTags}
      id={figureElementId(figureKey)}
      className={cn('group/figure my-5 flex flex-col items-center gap-2', className)}
    >
      {edit ? (
        picture
      ) : (
        <button
          type="button"
          aria-label={`Enlarge ${title}`}
          className="cursor-zoom-in rounded-md focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
          onClick={() => setZoomed(true)}
        >
          {picture}
        </button>
      )}
      {figcaption}
      {edit ? null : (
        <Dialog open={zoomed} onOpenChange={setZoomed}>
          <DialogContent className="sm:max-w-[min(90vw,1200px)]">
            <DialogHeader>
              <DialogTitle>{title}</DialogTitle>
              <DialogDescription>{text}</DialogDescription>
            </DialogHeader>
            <img
              src={figureImageUrl(projectId, figureKey, 'full')}
              alt={alt}
              className="mx-auto max-h-[75vh] max-w-full rounded-md bg-white object-contain"
            />
          </DialogContent>
        </Dialog>
      )}
    </figure>
  );
}

/** A `fig:` image inside a line of text (not a placement of its own): the picture, small. */
export function FigureInline({ figureKey, caption }: { figureKey: string; caption: string }) {
  const { can } = useProjectAccess();
  const environment = useContext(FiguresContext);
  const figure = environment?.figures.get(figureKey);
  if (!environment || !figure) {
    return <MissingMark label={`Missing figure: ${caption.trim() || figureKey}`} />;
  }
  return (
    <img
      src={figureImageUrl(environment.projectId, figureKey, 'thumb')}
      alt={altFor(figure, can.edit) || captionText(caption, figure)}
      loading="lazy"
      className="inline-block max-h-24 rounded border bg-white align-middle"
    />
  );
}

function MissingMark({ label }: { label: string }) {
  return (
    <span role="img" aria-label={label} title={label} className="text-muted-foreground">
      <ImageOff className="inline size-3.5 align-[-0.125em]" aria-hidden="true" />
    </span>
  );
}

interface FigureRefProps {
  figureKey: string;
  /** The reference begins a sentence: its abbreviation is capitalised ("Obr. 3.2"). */
  sentenceStart: boolean;
  /** How the book prints it (`referenceForm`): in parentheses, or not at all (drawn struck through). */
  form?: ReferenceForm;
  tags?: SourceTags;
}

/** `[fig:key]`: "obr. 3.2" linking to the figure, its picture on hover or keyboard focus. */
export function FigureRef({ figureKey, sentenceStart, form = 'keep', tags = {} }: FigureRefProps) {
  const environment = useContext(FiguresContext);
  const [peek, setPeek] = useState(false);
  // One surface over the text (issue #485): no picture while the selection toolbar shows or a
  // citation card is pinned, and one that shows closes when either opens.
  const blocked = usePeekBlocked();
  // Gone, not waiting underneath: the surface that blocked it closing does not bring it back.
  if (blocked && peek) setPeek(false);
  const figure = environment?.figures.get(figureKey);
  const number = environment?.numbers.get(figureKey);
  const { className, ...dataTags } = tags;
  if (!environment || !figure || number === undefined) {
    return (
      <span {...dataTags} className={className}>
        <MissingMark label={`Reference to a missing figure: ${figureKey}`} />
      </span>
    );
  }
  const link = (
    <HoverCard
      openDelay={200}
      closeDelay={100}
      open={peek && !blocked}
      onOpenChange={(open) => setPeek(open && !blocked)}
    >
      <HoverCardTrigger
        asChild
        // Its picture on a hovering pointer (Radix leaves a finger out) or the keyboard's focus,
        // not on the focus a tap gives the link (Chrome on a touch screen): the tap only jumps.
        onFocus={(event) => {
          if (!keyboardActedLast()) event.preventDefault();
        }}
      >
        <a
          {...dataTags}
          href={`#${figureElementId(figureKey)}`}
          className={cn(
            'text-primary underline-offset-2 hover:underline',
            // Not printed (a repeat, or a paragraph of its own): as the Write view draws a figure placed twice.
            form === 'drop' && 'line-through opacity-50',
            className,
          )}
          onClick={(event) => {
            event.preventDefault();
            document
              .getElementById(figureElementId(figureKey))
              ?.scrollIntoView({ block: 'center', behavior: 'smooth' });
          }}
        >
          {referenceText(environment.words, number, sentenceStart, isRebuiltTable(figure))}
        </a>
      </HoverCardTrigger>
      <HoverCardContent className="w-auto max-w-80 p-2">
        {isRebuiltTable(figure) ? (
          <FigureTable rows={figure.table ?? []} compact />
        ) : (
          <img
            src={figureImageUrl(environment.projectId, figureKey, 'thumb')}
            alt={captionText('', figure)}
            className="max-h-60 max-w-full rounded bg-white object-contain"
          />
        )}
      </HoverCardContent>
    </HoverCard>
  );
  return form === 'paren' ? <>({link})</> : link;
}
