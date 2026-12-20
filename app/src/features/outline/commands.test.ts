import { describe, expect, it } from 'vitest';

import type { OutlineNode } from '@/api/types';

import {
  applyInsert,
  applyPlacement,
  applyRemove,
  budgetMismatch,
  pagesTotal,
  placeholderNode,
  isSamePlace,
  planDrop,
  planIndent,
  planNewSibling,
  planOutdent,
  planShift,
  structureSnapshot,
  visibleOrder,
} from './commands';
import { assignPositions } from './model';

function node(
  id: string,
  parentId: string | null,
  orderIndex: number,
  extra: Partial<OutlineNode> = {},
) {
  return { ...placeholderNode(id, id.toUpperCase(), { parentId, orderIndex }, 3), ...extra };
}

// A
//   A1
//   A2
// B
//   B1
// C
const FLAT: OutlineNode[] = assignPositions([
  node('a', null, 0, { targetPages: 10 }),
  node('a1', 'a', 0),
  node('a2', 'a', 1),
  node('b', null, 1, { targetPages: 5 }),
  node('b1', 'b', 0),
  node('c', null, 2, { targetPages: 2.5 }),
]);

const order = (flat: readonly OutlineNode[]) =>
  assignPositions([...flat])
    .sort((x, y) => x.sectionNumber.localeCompare(y.sectionNumber, undefined, { numeric: true }))
    .map((item) => `${item.sectionNumber}:${item.id}`);

describe('outline command planning', () => {
  it('places a new sibling right after a row, or at the end of the top level', () => {
    expect(planNewSibling('a1', FLAT)).toEqual({ parentId: 'a', orderIndex: 1 });
    expect(planNewSibling(null, FLAT)).toEqual({ parentId: null, orderIndex: 3 });
  });

  it('indents under the previous sibling within the depth limit, outdents after the parent', () => {
    expect(planIndent('b', FLAT, 3)).toEqual({ parentId: 'a', orderIndex: 2 });
    expect(planIndent('b', FLAT, 1)).toBeNull();
    expect(planIndent('a', FLAT, 3)).toBeNull();
    expect(
      planIndent(
        'b',
        FLAT.map((n) => (n.id === 'a' ? { ...n, contentLocked: true } : n)),
        3,
      ),
    ).toBeNull();
    expect(planOutdent('a2', FLAT)).toEqual({ parentId: null, orderIndex: 1 });
    expect(planOutdent('a', FLAT)).toBeNull();
  });

  it('shifts among siblings and refuses to leave them', () => {
    expect(planShift('b', -1, FLAT)).toEqual({ parentId: null, orderIndex: 0 });
    expect(planShift('a', -1, FLAT)).toBeNull();
    expect(planShift('c', 1, FLAT)).toBeNull();
  });

  it('drops before, after or inside a row, never into the dragged subtree', () => {
    expect(planDrop('c', 'a1', 'before', FLAT, 3)).toEqual({ parentId: 'a', orderIndex: 0 });
    expect(planDrop('c', 'a', 'after', FLAT, 3)).toEqual({ parentId: null, orderIndex: 1 });
    expect(planDrop('c', 'b1', 'inside', FLAT, 3)).toEqual({ parentId: 'b1', orderIndex: 0 });
    expect(planDrop('a', 'a1', 'inside', FLAT, 3)).toBeNull();
    expect(planDrop('a', 'b1', 'inside', FLAT, 3)).toBeNull(); // A's subtree would reach level 4
    // Just below an open section: its first sub-section.
    expect(planDrop('c', 'a', 'first', FLAT, 3)).toEqual({ parentId: 'a', orderIndex: 0 });
  });

  it("knows a drop on the dragged row's own place (nothing to send)", () => {
    // 'a' is the first chapter: before itself, or after nothing, is where it is.
    expect(isSamePlace('a', { parentId: null, orderIndex: 0 }, FLAT)).toBe(true);
    expect(isSamePlace('a', { parentId: null, orderIndex: 1 }, FLAT)).toBe(false);
    // Last place in its own parent, said as "inside the parent": the same place.
    const last = FLAT.filter((item) => item.parentId === null).length;
    expect(isSamePlace('c', { parentId: null, orderIndex: last }, FLAT)).toBe(true);
    expect(isSamePlace('c', { parentId: 'a', orderIndex: 0 }, FLAT)).toBe(false);
  });

  it('applies moves, inserts and removals with contiguous sibling order', () => {
    expect(order(applyPlacement(FLAT, 'c', { parentId: 'a', orderIndex: 1 }))).toEqual([
      '1:a',
      '1.1:a1',
      '1.2:c',
      '1.3:a2',
      '2:b',
      '2.1:b1',
    ]);
    expect(order(applyInsert(FLAT, node('n', null, 0), { parentId: null, orderIndex: 1 }))).toEqual(
      ['1:a', '1.1:a1', '1.2:a2', '2:n', '3:b', '3.1:b1', '4:c'],
    );
    expect(order(applyRemove(FLAT, 'a'))).toEqual(['1:b', '1.1:b1', '2:c']);
  });

  it('snapshots structure with ids, titles and budgets only', () => {
    const [first] = structureSnapshot(FLAT);
    expect(first).toEqual({
      id: 'a',
      title: 'A',
      children: [
        { id: 'a1', title: 'A1', children: [] },
        { id: 'a2', title: 'A2', children: [] },
      ],
    });
    expect(structureSnapshot(FLAT, { withPages: true })[0]?.targetPages).toBe(10);
    expect(pagesTotal(FLAT)).toBe(17.5);
    expect(budgetMismatch(FLAT, 17.5)).toBe(true); // A (10) has children adding up to 2
    const balanced = FLAT.map((n) =>
      n.id === 'a' ? { ...n, targetPages: 2 } : n.id === 'b' ? { ...n, targetPages: 1 } : n,
    );
    expect(budgetMismatch(balanced, 5.5)).toBe(false);
    expect(budgetMismatch(balanced, 350)).toBe(true);
    expect(visibleOrder(FLAT, (id) => id === 'a').map((n) => n.id)).toEqual(['a', 'b', 'b1', 'c']);
  });
});
