import type { NodeStatus, OutlineNode } from '@/api/types';

/**
 * Pure functions over outline nodes — no React, no network. Mirrors
 * `api/domain/outline.py`'s tree/position math so the client can compute
 * optimistic `sectionNumber`/`level`/`cliKey` values for rows the server
 * hasn't confirmed yet, and so `OutlinePane` can render/navigate the tree
 * without waiting on a `?format=tree` refetch.
 */

export interface OutlineTree {
  node: OutlineNode;
  children: OutlineTree[];
}

function siblingsByParent(flat: readonly OutlineNode[]): Map<string | null, OutlineNode[]> {
  const byParent = new Map<string | null, OutlineNode[]>();
  for (const node of flat) {
    const list = byParent.get(node.parentId);
    if (list) list.push(node);
    else byParent.set(node.parentId, [node]);
  }
  for (const list of byParent.values()) list.sort((a, b) => a.orderIndex - b.orderIndex);
  return byParent;
}

/**
 * Returns copies of `flat` with `level`, `sectionNumber` ("1.2.1") and
 * `cliKey` ("1-2-1") recomputed from the current `parentId`/`orderIndex`
 * structure — 1-based, matching `api/domain/outline.py:assign_positions`.
 * Output preserves input order; inputs are never mutated.
 */
export function assignPositions(flat: readonly OutlineNode[]): OutlineNode[] {
  const byParent = siblingsByParent(flat);
  const positioned = new Map<string, OutlineNode>();

  function walk(parentId: string | null, path: readonly number[]): void {
    const siblings = byParent.get(parentId) ?? [];
    siblings.forEach((node, index) => {
      const nodePath = [...path, index + 1];
      positioned.set(node.id, {
        ...node,
        level: nodePath.length,
        sectionNumber: nodePath.join('.'),
        cliKey: nodePath.join('-'),
      });
      walk(node.id, nodePath);
    });
  }

  walk(null, []);
  return flat.map((node) => positioned.get(node.id) ?? node);
}

/** Nests a flat, positioned node list into root-level `OutlineTree`s. */
export function buildTree(flat: readonly OutlineNode[]): OutlineTree[] {
  const positioned = assignPositions(flat);
  const byParent = siblingsByParent(positioned);

  function build(parentId: string | null): OutlineTree[] {
    return (byParent.get(parentId) ?? []).map((node) => ({ node, children: build(node.id) }));
  }

  return build(null);
}

/** Inverse of `buildTree`: pre-order flatten nested `OutlineTree`s back into a flat list. */
export function flattenTree(tree: readonly OutlineTree[]): OutlineNode[] {
  const result: OutlineNode[] = [];

  function walk(nodes: readonly OutlineTree[]): void {
    for (const entry of nodes) {
      result.push(entry.node);
      walk(entry.children);
    }
  }

  walk(tree);
  return result;
}

/** Direct children of `parentId`, ordered by `orderIndex`. */
export function childrenOf(parentId: string | null, flat: readonly OutlineNode[]): OutlineNode[] {
  return flat
    .filter((node) => node.parentId === parentId)
    .sort((a, b) => a.orderIndex - b.orderIndex);
}

export function isLeaf(nodeId: string, flat: readonly OutlineNode[]): boolean {
  return !flat.some((node) => node.parentId === nodeId);
}

/** 1-based depth of `nodeId` in `flat` (a root node has depth 1); 0 if not found. */
export function depthOf(nodeId: string, flat: readonly OutlineNode[]): number {
  const byId = new Map(flat.map((node) => [node.id, node]));
  let depth = 0;
  let current: OutlineNode | undefined = byId.get(nodeId);
  while (current) {
    depth += 1;
    current = current.parentId ? byId.get(current.parentId) : undefined;
  }
  return depth;
}

/** Ids of every ancestor of `nodeId`, nearest first — used to auto-expand a path to a selection. */
export function ancestorIds(nodeId: string, flat: readonly OutlineNode[]): string[] {
  const byId = new Map(flat.map((node) => [node.id, node]));
  const result: string[] = [];
  let current = byId.get(nodeId)?.parentId ?? null;
  while (current) {
    result.push(current);
    current = byId.get(current)?.parentId ?? null;
  }
  return result;
}

/** Ids of every descendant of `nodeId` (not including itself), per `flat`'s parent links. */
export function descendantIds(nodeId: string, flat: readonly OutlineNode[]): Set<string> {
  const childrenByParent = new Map<string, string[]>();
  for (const node of flat) {
    if (node.parentId !== null) {
      const list = childrenByParent.get(node.parentId);
      if (list) list.push(node.id);
      else childrenByParent.set(node.parentId, [node.id]);
    }
  }
  const result = new Set<string>();
  const stack = [nodeId];
  while (stack.length > 0) {
    const current = stack.pop();
    if (current === undefined) continue;
    for (const childId of childrenByParent.get(current) ?? []) {
      if (!result.has(childId)) {
        result.add(childId);
        stack.push(childId);
      }
    }
  }
  return result;
}

/**
 * Prunes `tree` down to nodes whose title or section number contains `query` (case-insensitive),
 * plus every ancestor of a match so the path to it stays visible. A node's non-matching children
 * are dropped even if the node itself matches — narrower results than keeping whole matched
 * subtrees, but keeps the rule simple: a node survives iff it matches or one of its descendants
 * does. Returns `tree` unchanged (same reference) when `query` is blank.
 */
export function filterTree(tree: readonly OutlineTree[], query: string): OutlineTree[] {
  const normalized = query.trim().toLowerCase();
  if (!normalized) return tree as OutlineTree[];

  function filterEntry(entry: OutlineTree): OutlineTree | null {
    const selfMatches =
      entry.node.title.toLowerCase().includes(normalized) ||
      entry.node.sectionNumber.toLowerCase().includes(normalized);
    const filteredChildren = entry.children
      .map(filterEntry)
      .filter((child): child is OutlineTree => child !== null);
    if (!selfMatches && filteredChildren.length === 0) return null;
    return { node: entry.node, children: filteredChildren };
  }

  return tree.map(filterEntry).filter((entry): entry is OutlineTree => entry !== null);
}

/** Whether `node` (by title or section number) matches `query`, case-insensitively. */
export function nodeMatches(node: OutlineNode, query: string): boolean {
  const normalized = query.trim().toLowerCase();
  if (!normalized) return false;
  return (
    node.title.toLowerCase().includes(normalized) ||
    node.sectionNumber.toLowerCase().includes(normalized)
  );
}

/** `orderIndex` a new last-sibling child of `parentId` should get. */
export function nextOrderIndex(parentId: string | null, flat: readonly OutlineNode[]): number {
  const siblings = childrenOf(parentId, flat);
  if (siblings.length === 0) return 0;
  return Math.max(...siblings.map((node) => node.orderIndex)) + 1;
}

const STATUS_ORDER: readonly NodeStatus[] = ['not_started', 'drafting', 'review_ready', 'compiled'];
const rolledUpCache = new WeakMap<readonly OutlineNode[], Map<string, NodeStatus>>();

/**
 * Every row's status: a leaf's own; a chapter's from its sections (the server only tracks
 * leaves) - the status they all share; once all are at least `review_ready`, the least advanced
 * of them; else `drafting` (some under way, or mixed with untouched ones). One pass per outline
 * array, cached, so each row reads its status in O(1).
 */
export function rolledUpStatuses(flat: readonly OutlineNode[]): Map<string, NodeStatus> {
  const cached = rolledUpCache.get(flat);
  if (cached) return cached;
  const children = new Map<string, OutlineNode[]>();
  for (const node of flat) {
    if (node.parentId === null) continue;
    const list = children.get(node.parentId);
    if (list) list.push(node);
    else children.set(node.parentId, [node]);
  }
  const leafStatuses = new Map<string, Set<NodeStatus>>();
  const collect = (node: OutlineNode): Set<NodeStatus> => {
    const known = leafStatuses.get(node.id);
    if (known) return known;
    const kids = children.get(node.id) ?? [];
    const statuses = kids.length === 0 ? new Set([node.status]) : new Set<NodeStatus>();
    for (const kid of kids) for (const status of collect(kid)) statuses.add(status);
    leafStatuses.set(node.id, statuses);
    return statuses;
  };
  const out = new Map<string, NodeStatus>();
  for (const node of flat) {
    const statuses = collect(node);
    if (statuses.size === 1) out.set(node.id, [...statuses][0]!);
    else if (!statuses.has('not_started') && !statuses.has('drafting')) {
      out.set(
        node.id,
        STATUS_ORDER.find((status) => statuses.has(status))!,
      );
    } else out.set(node.id, 'drafting');
  }
  rolledUpCache.set(flat, out);
  return out;
}

export function rolledUpStatus(node: OutlineNode, flat: readonly OutlineNode[]): NodeStatus {
  return rolledUpStatuses(flat).get(node.id) ?? node.status;
}
