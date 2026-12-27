import { AlertTriangle } from 'lucide-react';

import { Button } from '@/components/ui/button';
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip';
import { altTextWarning, type AltTextGap } from '@/features/exports/lib/alt-text-gap';

/**
 * Issue #480 (the owner asked for words here): the sections of the current text whose pictures an
 * export prints with their caption as the alternative text, since only a confirmed alt text is
 * exported. A live region that is always there, so the warning is announced when it appears (the
 * dialog's description carries it when the dialog opens with it); `onReview` (a role that can
 * confirm) opens the Figures dialog on the first such picture.
 */
export function AltTextWarning({
  gap,
  onReview,
}: {
  gap: AltTextGap | null;
  onReview?: ((figureKey: string) => void) | undefined;
}) {
  const words = gap ? altTextWarning(gap) : null;
  return (
    <div
      role="status"
      data-testid="alt-text-warning"
      // Empty, it takes no room (and no gap of the dialog's stack) yet stays a live region.
      className={
        gap
          ? 'flex items-start gap-2 rounded-lg border border-warning/50 bg-warning/10 p-2.5'
          : 'sr-only'
      }
    >
      {gap && words ? (
        <>
          <AlertTriangle className="mt-0.5 size-3.5 shrink-0 text-warning-text" aria-hidden />
          <Tooltip>
            <TooltipTrigger asChild>
              <p className="min-w-0 flex-1 text-xs text-foreground" aria-hidden>
                {words.shown}
              </p>
            </TooltipTrigger>
            <TooltipContent className="max-w-sm">
              <ul>
                {gap.sections.map((s) => (
                  <li key={s.nodeId}>
                    <span className="font-mono">{s.number}</span> {s.title}
                  </li>
                ))}
              </ul>
            </TooltipContent>
          </Tooltip>
          <span className="sr-only">{words.full}</span>
          {onReview ? (
            <Button
              type="button"
              variant="outline"
              size="sm"
              className="h-7 shrink-0"
              onClick={() => onReview(gap.firstKey)}
            >
              Review
            </Button>
          ) : null}
        </>
      ) : null}
    </div>
  );
}
