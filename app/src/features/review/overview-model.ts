import type { OutlineNode, ReviewOverview } from '@/api/types';
import { parseReviewSummary } from '@/features/editor/lib/card-payloads';
import { buildTree, rolledUpIssues, type OutlineTree } from '@/features/outline/model';

function sum(values: readonly (number | null)[]): number | null {
  const known = values.filter((value): value is number => value !== null);
  return known.length > 0 ? known.reduce((a, b) => a + b, 0) : null;
}

/** A section's first open issue, as the overview lists it (`GET .../review`). */
export type FirstIssue = ReviewOverview['sections'][number]['firstIssue'];

/** One node of the overview's tree table: its own counts, and its subtree's for a chapter. */
export interface OverviewEntry {
  node: OutlineNode;
  /** Open issues of the node and everything below it. */
  major: number;
  minor: number;
  /** Sections (leaves) below it, the node itself for a leaf; and how many of them were reviewed. */
  sections: number;
  reviewed: number;
  /**
   * Issues the revision fixed and issues raised, over the sections whose review carries the
   * numbers (issue #310; `null` where none does: reviewed before the engine kept its rounds).
   */
  fixed: number | null;
  raised: number | null;
  /** A section the review loop revised, whose rounds the engine kept: what it changed opens. */
  revised: boolean;
  firstIssue: FirstIssue | null;
  children: OverviewEntry[];
}

/** One rendered row of the table. */
export interface OverviewRow {
  entry: OverviewEntry;
  depth: number;
  /** Has sub-sections shown in this view (a chapter that can open and close). */
  expandable: boolean;
  expanded: boolean;
}

export function isReviewed(node: OutlineNode): boolean {
  return node.reviewSummary !== null && node.reviewSummary !== undefined;
}

/** The outline as the overview's tree, with each node's open issues and review coverage. */
export function buildOverview(
  flat: readonly OutlineNode[],
  overview: ReviewOverview | undefined,
): OverviewEntry[] {
  const issues = rolledUpIssues(flat);
  const first = new Map((overview?.sections ?? []).map((s) => [s.nodeId, s.firstIssue]));
  function walk(entry: OutlineTree): OverviewEntry {
    const children = entry.children.map(walk);
    const counts = issues.get(entry.node.id) ?? { major: 0, minor: 0 };
    const leaf = children.length === 0;
    const summary = leaf ? parseReviewSummary(entry.node.reviewSummary) : null;
    return {
      node: entry.node,
      major: counts.major,
      minor: counts.minor,
      sections: leaf ? 1 : children.reduce((sum, child) => sum + child.sections, 0),
      reviewed: leaf
        ? Number(isReviewed(entry.node))
        : children.reduce((sum, child) => sum + child.reviewed, 0),
      fixed: leaf ? (summary?.fixedIssues ?? null) : sum(children.map((child) => child.fixed)),
      raised: leaf ? (summary?.raisedIssues ?? null) : sum(children.map((child) => child.raised)),
      revised: (summary?.revisionRounds ?? 0) > 0,
      firstIssue: first.get(entry.node.id) ?? null,
      children,
    };
  }
  return buildTree(flat).map(walk);
}

/** Has open issues of its own or below it. */
export function hasOpenIssues(entry: OverviewEntry): boolean {
  return entry.major + entry.minor > 0;
}

/**
 * The rows the table shows, in order: with `openOnly`, only the branches with open issues; a node's
 * children only while it is expanded.
 */
export function overviewRows(
  tree: readonly OverviewEntry[],
  { openOnly, expanded }: { openOnly: boolean; expanded: ReadonlySet<string> },
): OverviewRow[] {
  const rows: OverviewRow[] = [];
  function walk(entries: readonly OverviewEntry[], depth: number) {
    for (const entry of entries) {
      if (openOnly && !hasOpenIssues(entry)) continue;
      const shown = openOnly ? entry.children.filter(hasOpenIssues) : entry.children;
      const expandable = shown.length > 0;
      const isOpen = expandable && expanded.has(entry.node.id);
      rows.push({ entry, depth, expandable, expanded: isOpen });
      if (isOpen) walk(shown, depth + 1);
    }
  }
  walk(tree, 0);
  return rows;
}

/** Every node that has sub-sections: what "expand all" opens. */
export function parentIds(tree: readonly OverviewEntry[]): string[] {
  const ids: string[] = [];
  const walk = (entries: readonly OverviewEntry[]) => {
    for (const entry of entries) {
      if (entry.children.length > 0) {
        ids.push(entry.node.id);
        walk(entry.children);
      }
    }
  };
  walk(tree);
  return ids;
}

/**
 * The counts on the view switch: the nodes with open issues of their own (sections, and a chapter
 * whose own review has some), and all sections (leaves).
 */
export function sectionCounts(tree: readonly OverviewEntry[]): { open: number; all: number } {
  let open = 0;
  let all = 0;
  const walk = (entries: readonly OverviewEntry[]) => {
    for (const entry of entries) {
      const { node } = entry;
      if ((node.openMajorIssueCount ?? 0) + (node.openMinorIssueCount ?? 0) > 0) open += 1;
      if (entry.children.length > 0) walk(entry.children);
      else all += 1;
    }
  };
  walk(tree);
  return { open, all };
}
