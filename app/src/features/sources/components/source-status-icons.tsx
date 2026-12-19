import type { Source } from '@/api/types';
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip';
import {
  INDEX_STATE_PRESENTATION,
  indexLabel,
  indexState,
  RECORD_STATE_PRESENTATION,
  recordState,
  type StatePresentation,
} from '@/features/sources/lib/source-status';
import { cn } from '@/lib/utils';

interface StateIconProps {
  presentation: StatePresentation;
  /** Names the icon for assistive tech (`role="img"`); without one it is decorative. */
  label?: string;
  className?: string;
}

export function StateIcon({ presentation, label, className }: StateIconProps) {
  const Icon = presentation.icon;
  return (
    <Icon
      {...(label ? { role: 'img', 'aria-label': label } : { 'aria-hidden': true })}
      className={cn(
        'size-4 shrink-0',
        presentation.className,
        presentation.spin && 'animate-spin',
        className,
      )}
    />
  );
}

/** The source's knowledge-base state as one icon, its wording in a tooltip. */
export function IndexStatusIcon({
  source,
}: {
  source: Pick<Source, 'status' | 'jobs' | 'chunksCount'>;
}) {
  const label = indexLabel(source);
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <span className="inline-flex">
          <StateIcon presentation={INDEX_STATE_PRESENTATION[indexState(source)]} label={label} />
        </span>
      </TooltipTrigger>
      <TooltipContent>{label}</TooltipContent>
    </Tooltip>
  );
}

/** The bibliographic record's state as an icon; a failed lookup's error goes in the tooltip. */
export function RecordStatusIcon({
  source,
  className,
}: {
  source: Pick<Source, 'bibStatus' | 'jobs'>;
  className?: string;
}) {
  const state = recordState(source);
  const presentation = RECORD_STATE_PRESENTATION[state];
  return (
    <StateIcon
      presentation={presentation}
      label={presentation.label}
      {...(className ? { className } : {})}
    />
  );
}
