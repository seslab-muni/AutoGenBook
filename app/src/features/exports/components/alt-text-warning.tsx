import { useEffect, useState } from 'react';
import { AlertTriangle } from 'lucide-react';

import { Button } from '@/components/ui/button';
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip';
import { altTextWarning, type AltTextGap } from '@/features/exports/lib/alt-text-gap';

/**
 * Issue #480 (the owner asked for words here): the sections of the current text whose pictures an
 * export prints with their caption as the alternative text, since only a confirmed alt text is
 * exported. The text takes the keyboard focus to show every section with its title (and reads them
 * all to a screen reader); `onReview` (a role that can confirm) opens the Figures dialog on the
 * first such picture. The export dialog announces it (`AltTextAnnouncement`).
 */
export function AltTextWarning({
  gap,
  onReview,
}: {
  gap: AltTextGap | null;
  onReview?: ((figureKey: string) => void) | undefined;
}) {
  if (gap === null) return null;
  const words = altTextWarning(gap);
  return (
    <div
      data-testid="alt-text-warning"
      className="flex items-start gap-2 rounded-lg border border-warning/50 bg-warning/10 p-2.5"
    >
      <AlertTriangle className="mt-0.5 size-3.5 shrink-0 text-warning-text" aria-hidden />
      <Tooltip>
        <TooltipTrigger asChild>
          <p
            tabIndex={0}
            className="min-w-0 flex-1 rounded-sm text-xs text-foreground outline-none focus-visible:ring-[3px] focus-visible:ring-ring/50"
          >
            <span aria-hidden>{words.shown}</span>
            <span className="sr-only">{words.full}</span>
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
    </div>
  );
}

const ANNOUNCE_DELAY_MS = 250;

/**
 * The warning's words for a screen reader: a `status` region mounted with the dialog and filled a
 * moment later - a region that arrives with its text already in it is not announced.
 */
export function AltTextAnnouncement({ text }: { text: string }) {
  const [announced, setAnnounced] = useState('');
  useEffect(() => {
    const timer = setTimeout(() => setAnnounced(text), text ? ANNOUNCE_DELAY_MS : 0);
    return () => clearTimeout(timer);
  }, [text]);
  return (
    <div role="status" className="sr-only" data-testid="alt-text-announcement">
      {announced}
    </div>
  );
}
