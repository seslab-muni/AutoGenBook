import type { OutlineDraftNode, OutlineNode, OutlineTreeReplace } from '@/api/types';

/**
 * An outline draft (issue #185): what an import or a proposal would make of the outline, diffed
 * against it by the engine (`POST .../outline/parse`). Pure functions; no React, no network.
 */

export interface DraftRow extends Omit<OutlineDraftNode, 'children'> {
  /** Stable client key: the node id for matched/removed rows, minted for added ones. */
  key: string;
  children: DraftRow[];
}

/** Rows the user flipped: `true` keeps a row, `false` leaves it out. */
export type DraftChoices = Readonly<Record<string, boolean>>;

/**
 * Rows with stable keys: an existing node's id, else its place and title, so a draft read again (a
 * proposal filling in) keeps the user's choices and the rows' focus.
 */
export function keyDraft(nodes: readonly OutlineDraftNode[], parentKey = ''): DraftRow[] {
  return nodes.map((node, index) => {
    const key = node.id ?? `new:${parentKey}/${index}:${node.title}`;
    return { ...node, key, children: keyDraft(node.children ?? [], key) };
  });
}

/**
 * Whether a row goes into the outline. A removed row stays when merging (the default whenever a
 * removed node holds text), goes when replacing; a choice of the user's wins either way.
 */
export function included(row: DraftRow, choices: DraftChoices, merge: boolean): boolean {
  return choices[row.key] ?? (row.state === 'removed' ? merge : true);
}

/**
 * The `PUT /outline` body that applies the draft: matched and kept nodes by id, the rest new. A
 * row left out takes only itself away: what is kept below it (an existing section moved under a
 * new chapter, a removed section the user keeps) moves up into its place, never out of the outline.
 */
export function draftBody(
  rows: readonly DraftRow[],
  choices: DraftChoices,
  merge: boolean,
): OutlineTreeReplace {
  return rows.flatMap((row): OutlineTreeReplace => {
    const children = draftBody(row.children, choices, merge);
    if (!included(row, choices, merge)) return children;
    if (row.state === 'removed') {
      return [{ ...(row.id ? { id: row.id } : {}), title: row.title, children }];
    }
    return [
      {
        ...(row.id ? { id: row.id } : {}),
        title: row.title,
        ...(row.summary ? { summary: row.summary } : {}),
        ...(row.targetPages != null ? { targetPages: row.targetPages } : {}),
        children,
      },
    ];
  });
}

export interface DraftCounts {
  added: number;
  changed: number;
  removed: number;
  total: number;
}

export function draftCounts(rows: readonly DraftRow[]): DraftCounts {
  const counts: DraftCounts = { added: 0, changed: 0, removed: 0, total: 0 };
  function walk(items: readonly DraftRow[]) {
    for (const row of items) {
      counts.total += 1;
      if (row.state === 'added') counts.added += 1;
      else if (row.state === 'removed') counts.removed += 1;
      else if (row.renamedFrom || row.moved) counts.changed += 1;
      walk(row.children);
    }
  }
  walk(rows);
  return counts;
}

/** Whether any removed row holds drafted text or sub-sections in the live outline: merge by default. */
export function removesContent(rows: readonly DraftRow[], flat: readonly OutlineNode[]): boolean {
  const withText = new Set(
    flat.filter((node) => node.contentMarkdown.trim()).map((node) => node.id),
  );
  function walk(items: readonly DraftRow[]): boolean {
    return items.some(
      (row) =>
        (row.state === 'removed' && row.id !== null && withText.has(row.id ?? '')) ||
        walk(row.children),
    );
  }
  return walk(rows);
}
