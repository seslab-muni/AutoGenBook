import { describe, expect, it } from 'vitest';

import type { OutlineNode } from '@/api/types';

import {
  ancestorIds,
  assignPositions,
  buildTree,
  childrenOf,
  depthOf,
  descendantIds,
  filterTree,
  filterTreeByIssues,
  flattenTree,
  issueTotals,
  isLeaf,
  nextOrderIndex,
  nodeMatches,
  reviewIssuesLabel,
  rolledUpIssueCounts,
  rolledUpStatus,
} from './model';

function node(overrides: Partial<OutlineNode> & Pick<OutlineNode, 'id'>): OutlineNode {
  return {
    parentId: overrides.parentId ?? null,
    orderIndex: overrides.orderIndex ?? 0,
    cliKey: overrides.cliKey ?? null,
    title: overrides.title ?? overrides.id,
    summary: '',
    level: overrides.level ?? 0,
    sectionNumber: overrides.sectionNumber ?? '',
    status: 'not_started',
    targetPages: 1,
    wordBudget: 350,
    actualWords: 0,
    equationDensityLevel: 3,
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
    createdAt: '2026-01-01T00:00:00Z',
    updatedAt: '2026-01-01T00:00:00Z',
    ...overrides,
  };
}

// chapter1 -> section11, section12; chapter2 (root)
const FLAT: OutlineNode[] = [
  node({ id: 'chapter1', parentId: null, orderIndex: 0 }),
  node({ id: 'chapter2', parentId: null, orderIndex: 1 }),
  node({ id: 'section11', parentId: 'chapter1', orderIndex: 0 }),
  node({ id: 'section12', parentId: 'chapter1', orderIndex: 1 }),
];

describe('assignPositions', () => {
  it('derives level/sectionNumber/cliKey from parentId/orderIndex', () => {
    const positioned = assignPositions(FLAT);
    const byId = new Map(positioned.map((n) => [n.id, n]));

    expect(byId.get('chapter1')).toMatchObject({ level: 1, sectionNumber: '1', cliKey: '1' });
    expect(byId.get('chapter2')).toMatchObject({ level: 1, sectionNumber: '2', cliKey: '2' });
    expect(byId.get('section11')).toMatchObject({ level: 2, sectionNumber: '1.1', cliKey: '1-1' });
    expect(byId.get('section12')).toMatchObject({ level: 2, sectionNumber: '1.2', cliKey: '1-2' });
  });

  it('preserves input order and does not mutate inputs', () => {
    const positioned = assignPositions(FLAT);
    expect(positioned.map((n) => n.id)).toEqual(FLAT.map((n) => n.id));
    expect(FLAT[0]?.level).toBe(0);
  });
});

describe('buildTree / flattenTree', () => {
  it('nests root nodes with their children', () => {
    const tree = buildTree(FLAT);
    expect(tree.map((t) => t.node.id)).toEqual(['chapter1', 'chapter2']);
    expect(tree[0]?.children.map((t) => t.node.id)).toEqual(['section11', 'section12']);
    expect(tree[1]?.children).toEqual([]);
  });

  it('flattenTree is the inverse of buildTree (pre-order)', () => {
    const tree = buildTree(FLAT);
    expect(flattenTree(tree).map((n) => n.id)).toEqual([
      'chapter1',
      'section11',
      'section12',
      'chapter2',
    ]);
  });
});

describe('childrenOf / isLeaf', () => {
  it('returns direct children ordered by orderIndex', () => {
    expect(childrenOf('chapter1', FLAT).map((n) => n.id)).toEqual(['section11', 'section12']);
    expect(childrenOf(null, FLAT).map((n) => n.id)).toEqual(['chapter1', 'chapter2']);
  });

  it('isLeaf is true only for nodes with no children', () => {
    expect(isLeaf('chapter1', FLAT)).toBe(false);
    expect(isLeaf('section11', FLAT)).toBe(true);
    expect(isLeaf('chapter2', FLAT)).toBe(true);
  });
});

describe('depthOf / ancestorIds', () => {
  it('depthOf is 1-based', () => {
    expect(depthOf('chapter1', FLAT)).toBe(1);
    expect(depthOf('section11', FLAT)).toBe(2);
    expect(depthOf('missing', FLAT)).toBe(0);
  });

  it('ancestorIds lists parents nearest-first', () => {
    expect(ancestorIds('section11', FLAT)).toEqual(['chapter1']);
    expect(ancestorIds('chapter1', FLAT)).toEqual([]);
  });
});

describe('descendantIds', () => {
  it('excludes the node itself', () => {
    expect(descendantIds('chapter1', FLAT)).toEqual(new Set(['section11', 'section12']));
    expect(descendantIds('section11', FLAT)).toEqual(new Set());
  });
});

describe('nextOrderIndex', () => {
  it('is 0 for the first child, max+1 otherwise', () => {
    expect(nextOrderIndex(null, [])).toBe(0);
    expect(nextOrderIndex(null, FLAT)).toBe(2);
    expect(nextOrderIndex('chapter1', FLAT)).toBe(2);
  });
});

describe('nodeMatches', () => {
  it('matches title or sectionNumber case-insensitively', () => {
    const target = node({ id: 'x', title: 'Structural Analysis', sectionNumber: '2.1.3' });
    expect(nodeMatches(target, 'structural')).toBe(true);
    expect(nodeMatches(target, 'STRUCT')).toBe(true);
    expect(nodeMatches(target, '2.1')).toBe(true);
    expect(nodeMatches(target, 'nope')).toBe(false);
  });

  it('is false for a blank query', () => {
    expect(nodeMatches(node({ id: 'x', title: 'Anything' }), '  ')).toBe(false);
  });
});

describe('filterTree', () => {
  it('returns the same tree reference for a blank query', () => {
    const tree = buildTree(FLAT);
    expect(filterTree(tree, '  ')).toBe(tree);
  });

  it('keeps a matching leaf and its ancestors, dropping non-matching siblings', () => {
    const tree = buildTree(FLAT);
    const filtered = filterTree(tree, 'section11');

    expect(filtered.map((t) => t.node.id)).toEqual(['chapter1']);
    expect(filtered[0]?.children.map((t) => t.node.id)).toEqual(['section11']);
  });

  it('keeps a matching root with only its matching descendants', () => {
    const tree = buildTree(FLAT);
    const filtered = filterTree(tree, 'section1');

    expect(filtered.map((t) => t.node.id)).toEqual(['chapter1']);
    expect(filtered[0]?.children.map((t) => t.node.id)).toEqual(['section11', 'section12']);
  });

  it('returns an empty array when nothing matches', () => {
    const tree = buildTree(FLAT);
    expect(filterTree(tree, 'no such section')).toEqual([]);
  });
});

describe('rolledUpStatus (issue #239)', () => {
  const chapter = node({ id: 'c' });
  const leaf = (id: string, status: OutlineNode['status']) => node({ id, parentId: 'c', status });

  it('gives a chapter the status its sections share, else drafting', () => {
    const compiled = [chapter, leaf('a', 'compiled'), leaf('b', 'compiled')];
    expect(rolledUpStatus(chapter, compiled)).toBe('compiled');
    const mixed = [chapter, leaf('a', 'compiled'), leaf('b', 'not_started')];
    expect(rolledUpStatus(chapter, mixed)).toBe('drafting');
    const finished = [chapter, leaf('a', 'compiled'), leaf('b', 'review_ready')];
    expect(rolledUpStatus(chapter, finished)).toBe('review_ready');
    const fresh = [chapter, leaf('a', 'not_started')];
    expect(rolledUpStatus(chapter, fresh)).toBe('not_started');
  });

  it('keeps a leaf its own status', () => {
    const own = leaf('a', 'review_ready');
    expect(rolledUpStatus(own, [chapter, own])).toBe('review_ready');
  });
});

describe('open review issues (issue #310)', () => {
  const flat = [
    node({ id: 'c1' }),
    node({ id: 's1', parentId: 'c1', openMajorIssueCount: 2, openMinorIssueCount: 1 }),
    node({ id: 's2', parentId: 'c1', orderIndex: 1, openMinorIssueCount: 3 }),
    node({ id: 'c2', orderIndex: 1 }),
    node({ id: 's3', parentId: 'c2' }),
    node({ id: 's3a', parentId: 's3', openMinorIssueCount: 1 }),
    node({ id: 'c3', orderIndex: 2 }),
  ];

  it('a chapter sums its sections at every depth', () => {
    expect(rolledUpIssueCounts(flat[0]!, flat)).toEqual({ major: 2, minor: 4 });
    expect(rolledUpIssueCounts(flat[3]!, flat)).toEqual({ major: 0, minor: 1 });
    expect(rolledUpIssueCounts(flat[6]!, flat)).toEqual({ major: 0, minor: 0 });
    expect(issueTotals(flat)).toEqual({ major: 2, minor: 5 });
  });

  it('the filter keeps the sections with open issues and the path to them', () => {
    const ids = (tree: ReturnType<typeof buildTree>): string[] =>
      tree.flatMap((entry) => [entry.node.id, ...ids(entry.children)]);
    expect(ids(filterTreeByIssues(buildTree(flat)))).toEqual(['c1', 's1', 's2', 'c2', 's3', 's3a']);
    // The selected section stays, with its path.
    expect(ids(filterTreeByIssues(buildTree(flat), 'c3'))).toContain('c3');
    // Combined with the text filter: a chapter whose issue-bearing sections the text pruned goes.
    expect(ids(filterTreeByIssues(filterTree(buildTree(flat), 'c1')))).toEqual([]);
  });

  it('names the counts for assistive tech', () => {
    expect(reviewIssuesLabel({ major: 2, minor: 1 })).toBe(
      '2 major and 1 minor review issues open',
    );
    expect(reviewIssuesLabel({ major: 0, minor: 1 })).toBe('1 minor review issue open');
    expect(reviewIssuesLabel({ major: 3, minor: 0 })).toBe('3 major review issues open');
  });
});
