import { Bot, MessageSquare, type LucideIcon } from 'lucide-react';

import type { OutlineNode } from '@/api/types';
import { cn } from '@/lib/utils';

interface CountBadgeProps {
  count: number;
  label: string;
  icon: LucideIcon;
  className: string;
}

function CountBadge({ count, label, icon: Icon, className }: CountBadgeProps) {
  // `role="img"` makes the pill one labelled thing for assistive tech; the icon and digit are
  // presentational (the title is the tooltip). Small, so the section title keeps the row's width.
  return (
    <span
      role="img"
      aria-label={label}
      title={label}
      className={cn(
        'inline-flex h-4 min-w-4 shrink-0 items-center justify-center gap-0.5 px-1 text-[10px] leading-none font-semibold tabular-nums',
        className,
      )}
    >
      <Icon aria-hidden="true" className="size-2.5 shrink-0" />
      <span aria-hidden="true">{count}</span>
    </span>
  );
}

/**
 * The outline row's margin badges (issue #182): open comment threads (yellow, round) and AI
 * suggestions waiting for a decision (amber, square), from the node's `openCommentCount` /
 * `pendingSuggestionCount`. Each pill carries the margin card's icon for its kind (a message bubble,
 * a bot; issue #307), so the two differ by shape as well as colour, and the kind is in the
 * accessible name and tooltip. Renders nothing for a node with neither.
 */
export function NodeCountBadges({
  node,
}: {
  node: Pick<OutlineNode, 'openCommentCount' | 'pendingSuggestionCount'>;
}) {
  const comments = node.openCommentCount ?? 0;
  const suggestions = node.pendingSuggestionCount ?? 0;
  if (comments === 0 && suggestions === 0) return null;
  return (
    <>
      {comments > 0 ? (
        <CountBadge
          count={comments}
          label={`${comments} open ${comments === 1 ? 'comment' : 'comments'}`}
          icon={MessageSquare}
          className="rounded-full bg-yellow-400/30 text-yellow-900 dark:bg-yellow-400/25 dark:text-yellow-200"
        />
      ) : null}
      {suggestions > 0 ? (
        <CountBadge
          count={suggestions}
          label={`${suggestions} pending ${suggestions === 1 ? 'suggestion' : 'suggestions'}`}
          icon={Bot}
          className="rounded-[3px] bg-amber-500/30 text-amber-900 dark:bg-amber-500/25 dark:text-amber-200"
        />
      ) : null}
    </>
  );
}
