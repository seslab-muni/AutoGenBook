import { Badge } from '@/components/ui/badge';
import { reviewTypeLabel } from '@/features/editor/lib/card-payloads';
import { cn } from '@/lib/utils';

/**
 * A review issue's type as a chip. The reviewer names types freely (`consistency:duplicated
 * coverage`), so the chip never grows past its container: a long label ends in an ellipsis and
 * the whole label is its tooltip.
 */
export function ReviewTypeBadge({ type, className }: { type: string; className?: string }) {
  const label = reviewTypeLabel(type);
  return (
    <Badge variant="secondary" className={cn('max-w-full', className)} title={label}>
      <span className="min-w-0 truncate">{label}</span>
    </Badge>
  );
}
