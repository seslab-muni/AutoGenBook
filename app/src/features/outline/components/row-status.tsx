import { CircleAlert, TriangleAlert } from 'lucide-react';

import type { NodeStatus } from '@/api/types';
import { StatusBadge, StatusDot } from '@/components/status-badge';
import { reviewIssuesLabel, type IssueCounts } from '@/features/outline/model';
import { cn } from '@/lib/utils';

function hasIssues(issues: IssueCounts): boolean {
  return issues.major + issues.minor > 0;
}

/**
 * The tint and icon of the worst open severity, the margin's review cards' own (a triangle for
 * major, a circle for minor): the two differ by shape and word, never by colour alone.
 */
function severityLook(issues: IssueCounts) {
  return issues.major > 0
    ? { Icon: TriangleAlert, tint: 'bg-destructive/15 text-destructive-text', severity: 'major' }
    : { Icon: CircleAlert, tint: 'bg-warning/15 text-warning-text', severity: 'minor' };
}

interface RowStatusProps {
  status: NodeStatus;
  /** The row's open review issues, its sections' included. */
  issues: IssueCounts;
  className?: string;
}

/**
 * An outline row's status: the review speaks through it (issue #310) - "2 major" or, with no major
 * open, "3 minor" in place of the status - else the plain status badge. The visible words are the
 * start of what assistive tech reads, which also names the minor ones a major count hides.
 */
export function RowStatusBadge({ status, issues, className }: RowStatusProps) {
  if (!hasIssues(issues))
    return <StatusBadge status={status} {...(className ? { className } : {})} />;
  const { Icon, tint, severity } = severityLook(issues);
  const count = severity === 'major' ? issues.major : issues.minor;
  return (
    <span
      data-review-severity={severity}
      className={cn(
        'inline-flex w-fit shrink-0 items-center gap-1 rounded-full px-2 py-0.5 text-xs font-medium whitespace-nowrap',
        tint,
        className,
      )}
    >
      <Icon aria-hidden="true" className="size-3 shrink-0" />
      <span aria-hidden="true">
        {count} {severity}
      </span>
      <span className="sr-only">{reviewIssuesLabel(issues)}</span>
    </span>
  );
}

/** Where a badge does not fit: the severity's icon (its shape still says which), named in full. */
export function RowStatusDot({ status, issues, className }: RowStatusProps) {
  if (!hasIssues(issues))
    return <StatusDot status={status} {...(className ? { className } : {})} />;
  const { Icon, severity } = severityLook(issues);
  return (
    <Icon
      role="img"
      aria-label={reviewIssuesLabel(issues)}
      data-review-severity={severity}
      className={cn(
        'size-3 shrink-0',
        severity === 'major' ? 'text-destructive-text' : 'text-warning-text',
        className,
      )}
    />
  );
}
