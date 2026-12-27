import { useQuery } from '@tanstack/react-query';
import { Images, KeyRound, Sparkles } from 'lucide-react';

import { auth } from '@/api/queries/auth';
import type { OutlineNode, Source } from '@/api/types';
import { Checkbox } from '@/components/ui/checkbox';
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip';
import { SourceActionsMenu } from '@/features/sources/components/source-actions-menu';
import {
  IndexStatusIcon,
  RecordStatusIcon,
} from '@/features/sources/components/source-status-icons';
import { SourceTypeTile } from '@/features/sources/components/source-type-tile';
import { referenceSummary, referenceText } from '@/features/sources/lib/csl';
import { formatBytes, formatDate } from '@/features/sources/lib/source-format';
import { figuresNote, recordLabel } from '@/features/sources/lib/source-status';
import { useProjectAccess } from '@/features/projects/access';

/** Keeps the narrow "Used in" column to one line; the cell's `title` lists every node. */
const MAX_USED_IN_CHIPS = 3;

interface SourceRowProps {
  source: Source;
  citationCount: number;
  /** Outline nodes whose own source selection includes this source (issue #138). */
  usedIn: readonly OutlineNode[];
  selected: boolean;
  onSelectedChange: (selected: boolean) => void;
  onEditRecord: () => void;
  onDetach: () => void;
  onOpenFigures: () => void;
}

/** One line of the sources table; column widths come from the `<colgroup>` in `SourcesDialog`. */
export function SourceRow({
  source,
  citationCount,
  usedIn,
  selected,
  onSelectedChange,
  onEditRecord,
  onDetach,
  onOpenFigures,
}: SourceRowProps) {
  const summary = referenceSummary(source);
  const figures = source.figuresCount ?? 0;
  const undescribed = figuresNote(source);
  // The icon asks for a key only while the person looking has none (the note stays in the name).
  const { data: me } = useQuery(auth.me());
  const keyless = me?.llmKeyPolicy === 'required' && !me.llmKey;
  const figuresLabel = `${figures} ${figures === 1 ? 'figure' : 'figures'}${undescribed ? `: ${undescribed}` : ''}`;
  const { can } = useProjectAccess();

  return (
    <tr
      data-selected={selected || undefined}
      className="hover:bg-muted/30 data-selected:bg-accent/40"
    >
      <td className="py-1.5 pr-1 pl-3">
        {can.sources ? (
          <Checkbox
            checked={selected}
            onCheckedChange={(checked) => onSelectedChange(checked === true)}
            aria-label={`Select ${source.name}`}
          />
        ) : null}
      </td>
      <td className="overflow-hidden py-1.5 pr-3">
        <div className="flex min-w-0 items-center gap-2.5">
          <SourceTypeTile type={source.type} />
          <span className="truncate text-xs font-medium text-foreground" title={source.name}>
            {source.name}
          </span>
          {figures > 0 ? (
            <button
              type="button"
              aria-label={figuresLabel}
              title={figuresLabel}
              onClick={onOpenFigures}
              className="inline-flex shrink-0 items-center gap-1 rounded-full border px-1.5 font-mono text-[10px] text-muted-foreground hover:border-primary/40 hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
            >
              <Images className="size-3" aria-hidden="true" />
              {figures}
              {undescribed && keyless ? (
                <KeyRound className="size-3 text-warning-text" aria-hidden="true" />
              ) : null}
            </button>
          ) : null}
        </div>
      </td>
      <td className="overflow-hidden py-1.5 pr-3">
        <Tooltip>
          <TooltipTrigger asChild>
            {can.sources ? (
              <button
                type="button"
                onClick={onEditRecord}
                className="flex max-w-full min-w-0 items-center gap-1.5 rounded-sm text-left text-[11px] text-muted-foreground hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
              >
                <RecordStatusIcon source={source} className="size-3.5" />
                {summary ? <span className="truncate">{summary}</span> : null}
              </button>
            ) : (
              <span
                tabIndex={0}
                className="flex max-w-full min-w-0 items-center gap-1.5 rounded-sm text-[11px] text-muted-foreground focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
              >
                <RecordStatusIcon source={source} className="size-3.5" />
                {summary ? <span className="truncate">{summary}</span> : null}
              </span>
            )}
          </TooltipTrigger>
          <TooltipContent className="max-w-sm">
            <p className="font-semibold">{recordLabel(source)}</p>
            {source.bibRecord ? <p>{referenceText(source.bibRecord)}</p> : null}
          </TooltipContent>
        </Tooltip>
      </td>
      <td className="py-1.5 pr-3 text-right font-mono text-[11px] whitespace-nowrap text-muted-foreground">
        {formatBytes(source.sizeBytes)}
      </td>
      <td className="py-1.5 pr-3 text-[11px] whitespace-nowrap text-muted-foreground">
        {formatDate(source.uploadDate)}
      </td>
      <td className="py-1.5 pr-3">
        <IndexStatusIcon source={source} />
      </td>
      <td className="overflow-hidden py-1.5 pr-3">
        {usedIn.length > 0 ? (
          <span
            className="flex gap-1 overflow-hidden"
            title={`Selected on ${usedIn.map((node) => `§${node.sectionNumber}`).join(', ')}`}
          >
            {usedIn.slice(0, MAX_USED_IN_CHIPS).map((node) => (
              <span
                key={node.id}
                className="rounded-full border border-primary/30 bg-primary/10 px-1.5 font-mono text-[10px] font-semibold text-primary"
              >
                §{node.sectionNumber}
              </span>
            ))}
            {usedIn.length > MAX_USED_IN_CHIPS ? (
              <span className="font-mono text-[10px] text-muted-foreground">
                +{usedIn.length - MAX_USED_IN_CHIPS}
              </span>
            ) : null}
          </span>
        ) : (
          <span className="text-[11px] text-muted-foreground">—</span>
        )}
      </td>
      <td className="py-1.5 pr-3 text-right text-[11px]" title="Linked citations">
        <span className="inline-flex items-center gap-1 text-muted-foreground">
          <Sparkles className="size-3 text-warning-text" />
          {citationCount}
        </span>
      </td>
      <td className="py-1.5 pr-2 text-right">
        <SourceActionsMenu source={source} onEditRecord={onEditRecord} onDetach={onDetach} />
      </td>
    </tr>
  );
}
