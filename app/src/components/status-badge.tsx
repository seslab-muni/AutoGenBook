import { cn } from '@/lib/utils';
import type { NodeStatus } from '@/api/types';

const STATUS_LABEL: Record<NodeStatus, string> = {
  not_started: 'Not started',
  drafting: 'Drafting',
  review_ready: 'Review ready',
  compiled: 'Compiled',
};

const STATUS_CLASSES: Record<NodeStatus, string> = {
  not_started: 'bg-muted text-foreground/75',
  drafting: 'bg-warning/15 text-warning-text',
  review_ready: 'bg-info/15 text-info-text',
  compiled: 'bg-success/15 text-success-text',
};

/** The badge's colour at full strength: a dot has to carry it alone. */
const STATUS_DOT_CLASSES: Record<NodeStatus, string> = {
  not_started: 'bg-muted-foreground/45',
  drafting: 'bg-warning',
  review_ready: 'bg-info',
  compiled: 'bg-success',
};

interface StatusBadgeProps {
  status: NodeStatus;
  className?: string;
}

export function StatusBadge({ status, className }: StatusBadgeProps) {
  return (
    <span
      className={cn(
        'inline-flex w-fit shrink-0 items-center rounded-full px-2 py-0.5 text-xs font-medium whitespace-nowrap',
        STATUS_CLASSES[status],
        className,
      )}
    >
      {STATUS_LABEL[status]}
    </span>
  );
}

/** The status where a badge does not fit: a dot in its colour, named for assistive tech. */
export function StatusDot({ status, className }: StatusBadgeProps) {
  return (
    <span
      role="img"
      aria-label={STATUS_LABEL[status]}
      className={cn(
        'inline-block size-2 shrink-0 rounded-full',
        STATUS_DOT_CLASSES[status],
        className,
      )}
    />
  );
}
