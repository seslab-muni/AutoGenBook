import type { OutlineNode } from '@/api/types';

/** The sections of a chapter a key term may point to: the chapter itself and every node under it. */
export function chapterSections(chapter: OutlineNode, flat: readonly OutlineNode[]): OutlineNode[] {
  const children = new Map<string, OutlineNode[]>();
  for (const node of flat) {
    if (!node.parentId) continue;
    const list = children.get(node.parentId) ?? [];
    list.push(node);
    children.set(node.parentId, list);
  }
  const out: OutlineNode[] = [];
  const walk = (node: OutlineNode) => {
    out.push(node);
    for (const child of (children.get(node.id) ?? []).sort((a, b) => a.orderIndex - b.orderIndex))
      walk(child);
  };
  walk(chapter);
  return out;
}

/** The chapters (top-level nodes) in book order. */
export function chaptersOf(flat: readonly OutlineNode[]): OutlineNode[] {
  return flat.filter((n) => !n.parentId).sort((a, b) => a.orderIndex - b.orderIndex);
}

export interface DraftTerm {
  /** Stable while editing (React key); never sent. */
  key: string;
  term: string;
  definition: string;
  nodeId: string | null;
}

let counter = 0;
export function draftKey(): string {
  counter += 1;
  return `t${counter}`;
}
