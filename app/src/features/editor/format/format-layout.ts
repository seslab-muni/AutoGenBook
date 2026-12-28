import { NO_FORMAT_STATE, type FormatId, type FormatState, type FormatTarget } from './format-ids';

/** A control of the formatting toolbar: a command, or the heading menu. */
export type Entry = FormatId | 'heading';

/** The controls in their order, in groups (a separator between groups). */
export const FORMAT_GROUPS: readonly (readonly Entry[])[] = [
  ['editor.bold', 'editor.italic'],
  ['heading', 'editor.bulletList', 'editor.orderedList', 'editor.quote'],
  [
    'editor.cite',
    'editor.math',
    'editor.displayMath',
    'editor.table',
    'editor.link',
    'editor.code',
  ],
  ['editor.undo', 'editor.redo'],
];

/** Widths the row is laid out with (px): a control, the gap between children, a separator. */
export const CONTROL = { fine: 32, coarse: 40 } as const;
const GAP = 2;
const SEPARATOR = 9;

/**
 * How many of the controls (in order, flattened) fit in `width`: all of them, or as many as leave
 * room for the "More" button after them. Separators sit only between groups that both show.
 */
export function visibleCount(
  width: number,
  control: number,
  groups: readonly (readonly Entry[])[] = FORMAT_GROUPS,
): number {
  const total = groups.reduce((sum, group) => sum + group.length, 0);
  const widthFor = (count: number, more: boolean) => {
    let children = 0;
    let px = 0;
    let left = count;
    let groupsShown = 0;
    for (const group of groups) {
      const shown = Math.min(left, group.length);
      if (shown === 0) break;
      groupsShown += 1;
      children += shown;
      px += shown * control;
      left -= shown;
    }
    const separators = Math.max(0, groupsShown - 1);
    children += separators + (more ? 1 : 0);
    px += separators * SEPARATOR + (more ? control : 0);
    return px + Math.max(0, children - 1) * GAP;
  };
  if (!Number.isFinite(width) || widthFor(total, false) <= width) return total;
  for (let count = total - 1; count > 0; count -= 1) {
    if (widthFor(count, true) <= width) return count;
  }
  return 0;
}

export function sameState(a: FormatState, b: FormatState): boolean {
  const same = (x: ReadonlySet<FormatId>, y: ReadonlySet<FormatId>) =>
    x.size === y.size && [...x].every((id) => y.has(id));
  return a.heading === b.heading && same(a.can, b.can) && same(a.active, b.active);
}

/**
 * The target's state for `useSyncExternalStore`: read when first asked, and again after the
 * target's changes, once per frame at most; a read that shows the same keeps the old object.
 */
export function formatStateStore(target: FormatTarget | null) {
  let current: FormatState | null = null;
  const read = () => (target ? target.state() : NO_FORMAT_STATE);
  return {
    get: (): FormatState => (current ??= read()),
    subscribe: (listener: () => void): (() => void) => {
      if (!target) return () => undefined;
      let frame: number | null = null;
      const update = () => {
        frame = null;
        const next = read();
        if (current && sameState(current, next)) return;
        current = next;
        listener();
      };
      const unsubscribe = target.subscribe(() => {
        frame ??= requestAnimationFrame(update);
      });
      return () => {
        unsubscribe();
        if (frame !== null) cancelAnimationFrame(frame);
      };
    },
  };
}
