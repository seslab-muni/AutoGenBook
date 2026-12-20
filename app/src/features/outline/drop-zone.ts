import type { DropPosition } from '@/features/outline/commands';

/**
 * Where a row dragged over another lands, from the pointer's place on the target row (issue #294).
 * Vertically the row splits in halves: the upper half drops before it, the lower half after it.
 * Horizontally, as in file trees, the pointer decides the depth in the lower half: to the right of
 * the target's own icon it goes in as its child, otherwise beside it. A drag starts from the
 * handle left of the icon, so going in as a child is a small move to the right. Just below an
 * open section with sub-sections is its first sub-section, not its next sibling: there the lower
 * half goes in first.
 */
export interface DropPointer {
  /** Pointer position from the row line's top-left corner, in px. */
  x: number;
  y: number;
  /** The row line's height. */
  height: number;
  /** Where the target's icon starts on its line (its indent), in px. */
  iconStart: number;
  /** The target is expanded and has sub-sections showing below it. */
  open?: boolean;
}

/** How far into the target's icon the pointer has to be to drop as its child. */
export const CHILD_OFFSET_PX = 8;

export function dropZone({ x, y, height, iconStart, open = false }: DropPointer): DropPosition {
  if (y < height / 2) return 'before';
  if (open) return 'first';
  return x >= iconStart + CHILD_OFFSET_PX ? 'inside' : 'after';
}

/** Edge band of the tree, in px, where a drag scrolls it; and the most it scrolls per event. */
export const AUTO_SCROLL_EDGE_PX = 40;
const AUTO_SCROLL_MAX_STEP_PX = 16;

/**
 * How far to scroll the tree for a pointer `y` px from its top while dragging: up near the top
 * edge, down near the bottom, faster the closer to the edge; 0 in between.
 */
export function autoScrollStep(y: number, height: number): number {
  const fromBottom = height - y;
  if (y < AUTO_SCROLL_EDGE_PX)
    return -Math.ceil(
      ((AUTO_SCROLL_EDGE_PX - Math.max(0, y)) / AUTO_SCROLL_EDGE_PX) * AUTO_SCROLL_MAX_STEP_PX,
    );
  if (fromBottom < AUTO_SCROLL_EDGE_PX)
    return Math.ceil(
      ((AUTO_SCROLL_EDGE_PX - Math.max(0, fromBottom)) / AUTO_SCROLL_EDGE_PX) *
        AUTO_SCROLL_MAX_STEP_PX,
    );
  return 0;
}

/** How long a drag rests over a collapsed section before it opens. */
export const AUTO_EXPAND_MS = 600;
