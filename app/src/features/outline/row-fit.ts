/**
 * What an outline row gives up when its line is short (issue #259): each row line is a size
 * container, and these pick, per row, the line widths (after its indent) below which the status
 * badge becomes a dot, and below which the page budget and the source-scope pill give
 * way - from what the row actually holds (its section number's length, its state badges), so the
 * title keeps at least `TITLE_MIN_PX` and nothing pushes past the pane's edge.
 *
 * The class names are listed literally so Tailwind generates them.
 */

/** The narrowest a title gets while anything else on its line could still give way. */
export const TITLE_MIN_PX = 32;

const ICON = 16;
const NUMBER_CHAR = 6.7; // font-mono 11px
const PAGES = 44;
const SLOT_BADGE = 88; // the widest status badge ("Review ready")
const LOCK_BADGE = 24;
const COUNT_BADGE = 28; // icon and a digit or two
const SCOPE_PILL = 30;
/** Text and borders round differently per browser and zoom: a little to spare. */
const SPARE = 4;

/** Per density: the gap between a line's items, and the slot's width with the three actions. */
const DENSITY = {
  dense: { gap: 6, slotDot: 60 },
  normal: { gap: 8, slotDot: 76 },
} as const;

export interface RowContent {
  sectionNumber: string;
  contentLocked: boolean;
  countBadges: number;
  hasScopePill: boolean;
}

/** Line widths (px) below which the row compacts: the status to a dot, then the page budget away. */
export function rowFit(
  row: RowContent,
  density: keyof typeof DENSITY = 'normal',
): { dotBelow: number; pagesBelow: number } {
  const { gap: GAP, slotDot: SLOT_DOT } = DENSITY[density];
  const number = Math.ceil(row.sectionNumber.length * NUMBER_CHAR);
  const badges =
    (row.contentLocked ? LOCK_BADGE + GAP : 0) +
    row.countBadges * (COUNT_BADGE + GAP) +
    (row.hasScopePill ? SCOPE_PILL + GAP : 0);
  const withPages =
    ICON + GAP + number + GAP + TITLE_MIN_PX + badges + GAP + PAGES + GAP + SLOT_DOT + SPARE;
  return { pagesBelow: withPages, dotBelow: withPages - SLOT_DOT + SLOT_BADGE };
}

const STEPS = [160, 180, 200, 220, 240, 260, 280, 300, 320, 340, 360, 380, 400, 420, 440] as const;
export type Step = (typeof STEPS)[number];

/** The smallest listed width at or above `px` (the largest listed one past the end). */
export function stepAtLeast(px: number): Step {
  return STEPS.find((step) => step >= px) ?? STEPS[STEPS.length - 1]!;
}

/** Hidden below a line width. */
export const HIDE_BELOW: Record<Step, string> = {
  160: '@max-[160px]:hidden',
  180: '@max-[180px]:hidden',
  200: '@max-[200px]:hidden',
  220: '@max-[220px]:hidden',
  240: '@max-[240px]:hidden',
  260: '@max-[260px]:hidden',
  280: '@max-[280px]:hidden',
  300: '@max-[300px]:hidden',
  320: '@max-[320px]:hidden',
  340: '@max-[340px]:hidden',
  360: '@max-[360px]:hidden',
  380: '@max-[380px]:hidden',
  400: '@max-[400px]:hidden',
  420: '@max-[420px]:hidden',
  440: '@max-[440px]:hidden',
};

/** Shown (inline) below a line width: the status dot. */
export const DOT_BELOW: Record<Step, string> = {
  160: '@max-[160px]:inline-block',
  180: '@max-[180px]:inline-block',
  200: '@max-[200px]:inline-block',
  220: '@max-[220px]:inline-block',
  240: '@max-[240px]:inline-block',
  260: '@max-[260px]:inline-block',
  280: '@max-[280px]:inline-block',
  300: '@max-[300px]:inline-block',
  320: '@max-[320px]:inline-block',
  340: '@max-[340px]:inline-block',
  360: '@max-[360px]:inline-block',
  380: '@max-[380px]:inline-block',
  400: '@max-[400px]:inline-block',
  420: '@max-[420px]:inline-block',
  440: '@max-[440px]:inline-block',
};

/** The action/status slot at the dot's width below a line width. */
export const SLOT_NARROW_BELOW: Record<Step, string> = {
  160: '@max-[160px]:w-[3.75rem]',
  180: '@max-[180px]:w-[3.75rem]',
  200: '@max-[200px]:w-[3.75rem]',
  220: '@max-[220px]:w-[3.75rem]',
  240: '@max-[240px]:w-[3.75rem]',
  260: '@max-[260px]:w-[3.75rem]',
  280: '@max-[280px]:w-[3.75rem]',
  300: '@max-[300px]:w-[3.75rem]',
  320: '@max-[320px]:w-[3.75rem]',
  340: '@max-[340px]:w-[3.75rem]',
  360: '@max-[360px]:w-[3.75rem]',
  380: '@max-[380px]:w-[3.75rem]',
  400: '@max-[400px]:w-[3.75rem]',
  420: '@max-[420px]:w-[3.75rem]',
  440: '@max-[440px]:w-[3.75rem]',
};

/** The same in normal density, whose actions are larger. */
export const SLOT_NARROW_BELOW_NORMAL: Record<Step, string> = {
  160: '@max-[160px]:w-[4.75rem]',
  180: '@max-[180px]:w-[4.75rem]',
  200: '@max-[200px]:w-[4.75rem]',
  220: '@max-[220px]:w-[4.75rem]',
  240: '@max-[240px]:w-[4.75rem]',
  260: '@max-[260px]:w-[4.75rem]',
  280: '@max-[280px]:w-[4.75rem]',
  300: '@max-[300px]:w-[4.75rem]',
  320: '@max-[320px]:w-[4.75rem]',
  340: '@max-[340px]:w-[4.75rem]',
  360: '@max-[360px]:w-[4.75rem]',
  380: '@max-[380px]:w-[4.75rem]',
  400: '@max-[400px]:w-[4.75rem]',
  420: '@max-[420px]:w-[4.75rem]',
  440: '@max-[440px]:w-[4.75rem]',
};
