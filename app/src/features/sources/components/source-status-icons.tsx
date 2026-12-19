import type { Source } from '@/api/types';
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip';
import {
  INDEX_STATE_PRESENTATION,
  indexLabel,
  indexState,
  RECORD_STATE_PRESENTATION,
  recordLabel,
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

/** An icon whose wording shows in a tooltip; focusable, so the tooltip opens from the keyboard too. */
function TooltipIcon({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <span
          tabIndex={0}
          className="inline-flex rounded-sm focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
        >
          {children}
        </span>
      </TooltipTrigger>
      <TooltipContent>{label}</TooltipContent>
    </Tooltip>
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
    <TooltipIcon label={label}>
      <StateIcon presentation={INDEX_STATE_PRESENTATION[indexState(source)]} label={label} />
    </TooltipIcon>
  );
}

/** The bibliographic record's state as an icon, named with a failed lookup's error. */
export function RecordStatusIcon({
  source,
  className,
}: {
  source: Pick<Source, 'bibStatus' | 'jobs'>;
  className?: string;
}) {
  return (
    <StateIcon
      presentation={RECORD_STATE_PRESENTATION[recordState(source)]}
      label={recordLabel(source)}
      {...(className ? { className } : {})}
    />
  );
}

/** `RecordStatusIcon` with its wording in a tooltip, for where nothing else shows it. */
export function RecordStatusTooltipIcon({
  source,
}: {
  source: Pick<Source, 'bibStatus' | 'jobs'>;
}) {
  return (
    <TooltipIcon label={recordLabel(source)}>
      <RecordStatusIcon source={source} />
    </TooltipIcon>
  );
}
