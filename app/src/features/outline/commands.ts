import type { OutlineNode, OutlineTreeReplace } from '@/api/types';
import { childrenOf, depthOf, descendantIds } from '@/features/outline/model';

/**
 * Pure planning for the keyboard-first tree editor (issue #185): where a node goes for each
 * structural command, or `null` when the command cannot apply. The server re-validates every move
 * (`OutlineService.update`); these only keep the UI from proposing what it would reject.
 */

export interface Placement {
  parentId: string | null;
  orderIndex: number;
}

/** `inside` is its last sub-section, `first` its first one (just below an open section). */
export type DropPosition = 'before' | 'after' | 'inside' | 'first';

/** Levels `nodeId`'s subtree spans (1 for a leaf). */
export function subtreeHeight(nodeId: string, flat: readonly OutlineNode[]): number {
  const children = childrenOf(nodeId, flat);
  return 1 + Math.max(0, ...children.map((child) => subtreeHeight(child.id, flat)));
}

/** Why a row at the project's deepest allowed level takes no sub-sections. */
export function depthLimitMessage(maxOutlineLevels: number): string {
  return `Outline depth is ${maxOutlineLevels} ${maxOutlineLevels === 1 ? 'level' : 'levels'} (project settings)`;
}

function fits(
  nodeId: string,
  parentId: string | null,
  flat: readonly OutlineNode[],
  maxLevels: number,
) {
  const parentDepth = parentId ? depthOf(parentId, flat) : 0;
  return parentDepth + subtreeHeight(nodeId, flat) <= maxLevels;
}

function siblingIndex(node: OutlineNode, flat: readonly OutlineNode[]): number {
  return childrenOf(node.parentId, flat).findIndex((item) => item.id === node.id);
}

function blockedParent(parentId: string | null, flat: readonly OutlineNode[]): boolean {
  return parentId !== null && Boolean(flat.find((item) => item.id === parentId)?.contentLocked);
}

/** A new sibling right after `afterId` (or the last chapter when `afterId` is null). */
export function planNewSibling(afterId: string | null, flat: readonly OutlineNode[]): Placement {
  const after = afterId ? flat.find((item) => item.id === afterId) : undefined;
  if (!after) return { parentId: null, orderIndex: childrenOf(null, flat).length };
  return { parentId: after.parentId, orderIndex: siblingIndex(after, flat) + 1 };
}

/** Becomes the last child of its previous sibling. */
export function planIndent(
  nodeId: string,
  flat: readonly OutlineNode[],
  maxLevels: number,
): Placement | null {
  const node = flat.find((item) => item.id === nodeId);
  if (!node) return null;
  const previous = childrenOf(node.parentId, flat)[siblingIndex(node, flat) - 1];
  if (
    !previous ||
    blockedParent(previous.id, flat) ||
    !fits(nodeId, previous.id, flat, maxLevels)
  ) {
    return null;
  }
  return { parentId: previous.id, orderIndex: childrenOf(previous.id, flat).length };
}

/** Becomes the sibling right after its parent. */
export function planOutdent(nodeId: string, flat: readonly OutlineNode[]): Placement | null {
  const node = flat.find((item) => item.id === nodeId);
  const parent = node?.parentId ? flat.find((item) => item.id === node.parentId) : undefined;
  if (!parent) return null;
  return { parentId: parent.parentId, orderIndex: siblingIndex(parent, flat) + 1 };
}

/** One step up (`-1`) or down (`1`) among its siblings. */
export function planShift(
  nodeId: string,
  delta: -1 | 1,
  flat: readonly OutlineNode[],
): Placement | null {
  const node = flat.find((item) => item.id === nodeId);
  if (!node) return null;
  const index = siblingIndex(node, flat) + delta;
  if (index < 0 || index >= childrenOf(node.parentId, flat).length) return null;
  return { parentId: node.parentId, orderIndex: index };
}

/** Where a dragged node lands relative to the row it is dropped on. */
export function planDrop(
  dragId: string,
  targetId: string,
  position: DropPosition,
  flat: readonly OutlineNode[],
  maxLevels: number,
): Placement | null {
  if (dragId === targetId || descendantIds(dragId, flat).has(targetId)) return null;
  const target = flat.find((item) => item.id === targetId);
  const drag = flat.find((item) => item.id === dragId);
  if (!target || !drag) return null;
  let placement: Placement;
  if (position === 'inside') {
    placement = { parentId: target.id, orderIndex: childrenOf(target.id, flat).length };
  } else if (position === 'first') {
    placement = { parentId: target.id, orderIndex: 0 };
  } else {
    const siblings = childrenOf(target.parentId, flat).filter((item) => item.id !== dragId);
    const index = siblings.findIndex((item) => item.id === targetId);
    placement = {
      parentId: target.parentId,
      orderIndex: position === 'before' ? index : index + 1,
    };
  }
  if (
    blockedParent(placement.parentId, flat) ||
    !fits(dragId, placement.parentId, flat, maxLevels)
  ) {
    return null;
  }
  return placement;
}

/** Whether `placement` would leave `nodeId` where it is (a drop on its own place: nothing to do). */
export function isSamePlace(
  nodeId: string,
  placement: Placement,
  flat: readonly OutlineNode[],
): boolean {
  const node = flat.find((item) => item.id === nodeId);
  if (!node || node.parentId !== placement.parentId) return false;
  const siblings = childrenOf(node.parentId, flat);
  const others = siblings.length - 1;
  return (
    Math.min(placement.orderIndex, others) === siblings.findIndex((item) => item.id === nodeId)
  );
}

/**
 * The outline as a `PUT /outline` body that restores its structure: ids and titles (and, with
 * `withPages`, page budgets) only, so every other field of every node stays as stored. What undo
 * and redo of a structural edit send; budgets only for fitting, the one edit that changes them all.
 */
export function structureSnapshot(
  flat: readonly OutlineNode[],
  {
    withPages = false,
    withSummaries = false,
  }: { withPages?: boolean; withSummaries?: boolean } = {},
): OutlineTreeReplace {
  function build(parentId: string | null): OutlineTreeReplace {
    return childrenOf(parentId, flat).map((node) => ({
      id: node.id,
      title: node.title,
      ...(withPages ? { targetPages: node.targetPages } : {}),
      ...(withSummaries ? { summary: node.summary } : {}),
      children: build(node.id),
    }));
  }
  return build(null);
}

/** The nodes in visible (pre-order) order, skipping collapsed subtrees. */
export function visibleOrder(
  flat: readonly OutlineNode[],
  isCollapsed: (nodeId: string) => boolean,
): OutlineNode[] {
  const out: OutlineNode[] = [];
  function walk(parentId: string | null) {
    for (const node of childrenOf(parentId, flat)) {
      out.push(node);
      if (!isCollapsed(node.id)) walk(node.id);
    }
  }
  walk(null);
  return out;
}

/** Sum of the top-level page budgets, rounded to tenths. */
export function pagesTotal(flat: readonly OutlineNode[]): number {
  return (
    Math.round(childrenOf(null, flat).reduce((sum, node) => sum + node.targetPages, 0) * 10) / 10
  );
}

function renumber(
  items: OutlineNode[],
  parentId: string | null,
  ordered: readonly string[],
): OutlineNode[] {
  const index = new Map(ordered.map((id, at) => [id, at]));
  return items.map((item) => {
    const at = index.get(item.id);
    return at === undefined ? item : { ...item, parentId, orderIndex: at };
  });
}

/** `flat` with `nodeId` moved to `placement` and both sibling groups renumbered (the server's order). */
export function applyPlacement(
  flat: readonly OutlineNode[],
  nodeId: string,
  placement: Placement,
): OutlineNode[] {
  const node = flat.find((item) => item.id === nodeId);
  if (!node) return [...flat];
  const oldSiblings = childrenOf(node.parentId, flat)
    .map((item) => item.id)
    .filter((id) => id !== nodeId);
  const newSiblings = childrenOf(placement.parentId, flat)
    .map((item) => item.id)
    .filter((id) => id !== nodeId);
  newSiblings.splice(Math.max(0, Math.min(placement.orderIndex, newSiblings.length)), 0, nodeId);
  let items = renumber([...flat], node.parentId, oldSiblings);
  items = renumber(items, placement.parentId, newSiblings);
  return items;
}

/** `flat` with `node` inserted at `placement`. */
export function applyInsert(
  flat: readonly OutlineNode[],
  node: OutlineNode,
  placement: Placement,
): OutlineNode[] {
  return applyPlacement(
    [...flat, { ...node, ...placement, orderIndex: Number.MAX_SAFE_INTEGER }],
    node.id,
    placement,
  );
}

/** `flat` without `nodeId` and its subtree, the remaining siblings renumbered. */
export function applyRemove(flat: readonly OutlineNode[], nodeId: string): OutlineNode[] {
  const node = flat.find((item) => item.id === nodeId);
  if (!node) return [...flat];
  const gone = descendantIds(nodeId, flat);
  gone.add(nodeId);
  const rest = flat.filter((item) => !gone.has(item.id));
  return renumber(
    rest,
    node.parentId,
    childrenOf(node.parentId, rest).map((item) => item.id),
  );
}

const WORDS_PER_PAGE = 350;

/** A row the server has not confirmed yet (an optimistic insert, or a new row being named). */
export function placeholderNode(
  id: string,
  title: string,
  placement: Placement,
  equationDensityLevel: number,
): OutlineNode {
  const now = new Date().toISOString();
  return {
    id,
    ...placement,
    cliKey: null,
    title,
    summary: '',
    level: 0,
    sectionNumber: '',
    status: 'not_started',
    targetPages: 1,
    wordBudget: WORDS_PER_PAGE,
    actualWords: 0,
    equationDensityLevel,
    mathLevel: 'rigorous',
    subPrompt: null,
    contentMarkdown: '',
    contentLatex: '',
    ragCitations: [],
    reviewerScore: null,
    reviewerNotes: null,
    contentLocked: false,
    sourceScope: 'inherit',
    sourceIds: [],
    createdAt: now,
    updatedAt: now,
  };
}

/**
 * Whether the page budgets do not add up: the top level against the book's budget, or any node
 * against its children (within half a page). What offers "fit to budget".
 */
export function budgetMismatch(flat: readonly OutlineNode[], totalPagesBudget: number): boolean {
  if (flat.length === 0) return false;
  if (Math.abs(pagesTotal(flat) - totalPagesBudget) >= 0.5) return true;
  return flat.some((node) => {
    const children = childrenOf(node.id, flat);
    if (children.length === 0) return false;
    const sum = children.reduce((total, child) => total + child.targetPages, 0);
    return Math.abs(sum - node.targetPages) >= 0.5;
  });
}
