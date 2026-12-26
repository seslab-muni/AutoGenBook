import { CircleDashed, Contrast, ScanSearch, TriangleAlert, type LucideIcon } from 'lucide-react';

import type { CitationStatus } from '@/features/editor/lib/citation-evidence';

/** The citation chip's look, shared by the read-only view (`CitationChip`) and the Write view's DOM chips (`node-views.ts`). */
export const CHIP_CLASS =
  'not-prose mx-0.5 inline-flex max-w-72 items-center gap-1 rounded-full border px-1.5 py-0.5 align-baseline text-[11px] font-medium whitespace-nowrap';
// The hover tint stays light enough for the label's 4.5:1 contrast (at /20 it was 4.49:1); the label is
// `primary-text`, lighter than the primary in dark, where the primary on its tint over a card was 4.29:1.
export const CHIP_RESOLVED =
  'border-primary/30 bg-primary/10 text-primary-text hover:bg-primary/15';
export const CHIP_UNRESOLVED =
  'cursor-default border-dashed border-muted-foreground/40 text-muted-foreground';

/**
 * Issue #367: a status changes the chip's icon and border, never its colour alone - a scan for the
 * system's check that passed it, a circle with one half shaded for one it found partly supported
 * (issue #387), a warning sign for one it flagged, a dashed circle and a dashed border for a
 * citation it never judged.
 *
 * The colours rank the statuses as the review cards rank issues: passed stays the neutral chip, partly
 * supported takes the minor-issue amber (on the labelled set 70 % of such pairs do not support their
 * sentence, docs/ENGINE_REWRITE.md A.9), flagged the major-issue red. Every tint keeps the label at
 * 4.5:1 or more in both themes, hovered too.
 */
export const STATUS_ICON: Record<CitationStatus, LucideIcon> = {
  checked: ScanSearch,
  partial: Contrast,
  flagged: TriangleAlert,
  unchecked: CircleDashed,
};
export const CHIP_STATUS: Record<CitationStatus, string> = {
  checked: '',
  // In dark the amber border is softened and the red border and tint lit, so flagged stays the louder.
  partial:
    'border-warning bg-warning/15 text-warning-text hover:bg-warning/25 dark:border-warning/60',
  flagged:
    'border-destructive bg-destructive/12 font-semibold text-destructive-text hover:bg-destructive/20 dark:border-destructive-text/80 dark:bg-destructive-text/15 dark:hover:bg-destructive-text/20',
  unchecked: 'border-dashed',
};

/** A status's own colour where it is shown as an icon or a line of text (the evidence dialog, the review overview). */
export const STATUS_TONE: Record<CitationStatus, string> = {
  checked: 'text-muted-foreground',
  partial: 'text-warning-text',
  flagged: 'font-semibold text-destructive-text',
  unchecked: 'text-muted-foreground',
};

type IconNode = readonly (readonly [string, Readonly<Record<string, string>>])[];

/**
 * The same four icons as drawing instructions, for the Write view's DOM chips (no React there):
 * lucide's own nodes for `ScanSearch`, `Contrast`, `TriangleAlert` and `CircleDashed`.
 */
export const ICON_NODES: Record<CitationStatus, IconNode> = {
  checked: [
    ['path', { d: 'M3 7V5a2 2 0 0 1 2-2h2' }],
    ['path', { d: 'M17 3h2a2 2 0 0 1 2 2v2' }],
    ['path', { d: 'M21 17v2a2 2 0 0 1-2 2h-2' }],
    ['path', { d: 'M7 21H5a2 2 0 0 1-2-2v-2' }],
    ['circle', { cx: '12', cy: '12', r: '3' }],
    ['path', { d: 'm16 16-1.9-1.9' }],
  ],
  partial: [
    ['circle', { cx: '12', cy: '12', r: '10' }],
    ['path', { d: 'M12 18a6 6 0 0 0 0-12z' }],
  ],
  flagged: [
    ['path', { d: 'm21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3' }],
    ['path', { d: 'M12 9v4' }],
    ['path', { d: 'M12 17h.01' }],
  ],
  unchecked: [
    ['path', { d: 'M10.1 2.182a10 10 0 0 1 3.8 0' }],
    ['path', { d: 'M13.9 21.818a10 10 0 0 1-3.8 0' }],
    ['path', { d: 'M17.609 3.721a10 10 0 0 1 2.69 2.7' }],
    ['path', { d: 'M2.182 13.9a10 10 0 0 1 0-3.8' }],
    ['path', { d: 'M20.279 17.609a10 10 0 0 1-2.7 2.69' }],
    ['path', { d: 'M21.818 10.1a10 10 0 0 1 0 3.8' }],
    ['path', { d: 'M3.721 6.391a10 10 0 0 1 2.7-2.69' }],
    ['path', { d: 'M6.391 20.279a10 10 0 0 1-2.69-2.7' }],
  ],
};
