import { describe, expect, it } from 'vitest';

import type { OutlineNode } from '@/api/types';

import { buildOverview, overviewRows, parentIds, sectionCounts } from './overview-model';

function node(overrides: Partial<OutlineNode> & Pick<OutlineNode, 'id'>): OutlineNode {
  return {
    parentId: null,
    orderIndex: 0,
    title: overrides.id,
    sectionNumber: overrides.id,
    status: 'review_ready',
    targetPages: 1,
    reviewSummary: null,
    ...overrides,
  } as OutlineNode;
}

const reviewed = { okToKeep: true, issueCount: 0 };
// Chapter 1 with a three-level branch, chapter 2 clean, chapter 3 not reviewed.
const flat = [
  node({ id: 'c1' }),
  node({ id: 's11', parentId: 'c1', reviewSummary: reviewed, openMajorIssueCount: 1 }),
  node({ id: 's12', parentId: 'c1', orderIndex: 1 }),
  node({ id: 's121', parentId: 's12', reviewSummary: reviewed, openMinorIssueCount: 2 }),
  node({ id: 's122', parentId: 's12', orderIndex: 1, reviewSummary: reviewed }),
  node({ id: 'c2', orderIndex: 1 }),
  node({ id: 's21', parentId: 'c2', reviewSummary: reviewed }),
  node({ id: 'c3', orderIndex: 2 }),
  node({ id: 's31', parentId: 'c3' }),
];

const ids = (rows: ReturnType<typeof overviewRows>) => rows.map((row) => row.entry.node.id);

describe('the review overview model (issue #310)', () => {
  const overview = {
    sections: [
      {
        nodeId: 's11',
        firstIssue: {
          commentId: 'x',
          type: 'grounding',
          severity: 'major' as const,
          description: 'd',
        },
      },
    ],
    types: [],
    citations: { checked: 0, partial: 0, flagged: 0, unchecked: 0, unsupportedClaims: 0 },
  };
  const tree = buildOverview(flat, overview);

  it('marks a section the review revised (rounds kept); never a parent', () => {
    const revised = buildOverview(
      flat.map((n) =>
        n.id === 's11' || n.id === 's21'
          ? { ...n, reviewSummary: { ...reviewed, revisionRounds: n.id === 's11' ? 2 : 0 } }
          : n,
      ),
      overview,
    );
    const [c1, c2] = revised;
    expect([c1!.revised, c1!.children[0]!.revised]).toEqual([false, true]);
    expect(c2!.children[0]!.revised).toBe(false);
  });

  it('parents sum their children, at every depth', () => {
    const [c1, c2, c3] = tree;
    expect([c1!.major, c1!.minor, c1!.sections, c1!.reviewed]).toEqual([1, 2, 3, 3]);
    expect([c2!.major, c2!.minor, c2!.reviewed]).toEqual([0, 0, 1]);
    expect([c3!.sections, c3!.reviewed]).toEqual([1, 0]);
    expect(c1!.children[0]!.firstIssue?.type).toBe('grounding');
    expect(sectionCounts(tree)).toEqual({ open: 2, all: 5 });
    expect(parentIds(tree)).toEqual(['c1', 's12', 'c2', 'c3']);
  });

  it('"open issues" hides the clean branches; a collapsed node hides its children', () => {
    const all = new Set(parentIds(tree));
    expect(ids(overviewRows(tree, { openOnly: true, expanded: all }))).toEqual([
      'c1',
      's11',
      's12',
      's121',
    ]);
    expect(ids(overviewRows(tree, { openOnly: false, expanded: all }))).toHaveLength(9);
    const rows = overviewRows(tree, { openOnly: true, expanded: new Set(['c1']) });
    expect(ids(rows)).toEqual(['c1', 's11', 's12']);
    expect(rows.find((row) => row.entry.node.id === 's12')).toMatchObject({
      expandable: true,
      expanded: false,
      depth: 1,
    });
    // A chapter whose children are all clean has nothing to open in the "open issues" view.
    expect(overviewRows(tree, { openOnly: false, expanded: all })[5]).toMatchObject({
      expandable: true,
    });
  });
});
