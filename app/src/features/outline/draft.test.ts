import { describe, expect, it } from 'vitest';

import type { OutlineNode } from '@/api/types';

import { placeholderNode } from './commands';
import { draftBody, draftCounts, included, keyDraft, removesContent, type DraftRow } from './draft';

function row(
  title: string,
  state: DraftRow['state'],
  children: DraftRow[] = [],
  id: string | null = state === 'added' ? null : title.toLowerCase(),
): DraftRow {
  return {
    key: id ?? `new-${title}`,
    id,
    title,
    summary: '',
    targetPages: null,
    state,
    renamedFrom: null,
    moved: false,
    children,
  };
}

// New "Part I" wraps an existing section; an old chapter is removed with a section the user keeps.
const ROWS: DraftRow[] = [
  row('Part I', 'added', [row('Intro', 'matched'), row('Fresh', 'added')]),
  row('Old', 'removed', [row('Kept child', 'removed')]),
];

describe('outline drafts', () => {
  it('removed rows follow merge or replace unless the user chose', () => {
    expect(included(ROWS[1]!, {}, true)).toBe(true);
    expect(included(ROWS[1]!, {}, false)).toBe(false);
    expect(included(ROWS[1]!, { old: true }, false)).toBe(true);
  });

  it('leaving a row out never drops what is kept below it', () => {
    const body = draftBody(ROWS, { 'new-Part I': false, 'kept child': true }, false);
    expect(body).toEqual([
      { id: 'intro', title: 'Intro', children: [] },
      { title: 'Fresh', children: [] },
      { id: 'kept child', title: 'Kept child', children: [] },
    ]);
  });

  it('merging keeps removed rows by id; counts reflect the diff', () => {
    expect(draftBody(ROWS, {}, true)[1]).toEqual({
      id: 'old',
      title: 'Old',
      children: [{ id: 'kept child', title: 'Kept child', children: [] }],
    });
    expect(draftCounts(ROWS)).toEqual({ added: 2, changed: 0, removed: 2, total: 5 });
  });

  it('merges by default only when a removed node holds text', () => {
    const flat: OutlineNode[] = [
      {
        ...placeholderNode('old', 'Old', { parentId: null, orderIndex: 0 }, 3),
        contentMarkdown: 'Text.',
      },
    ];
    expect(removesContent(ROWS, flat)).toBe(true);
    expect(removesContent(ROWS, [{ ...flat[0]!, contentMarkdown: '' }])).toBe(false);
  });

  it('keys added rows and keeps ids as keys', () => {
    const [first] = keyDraft([
      {
        id: null,
        title: 'A',
        summary: '',
        targetPages: null,
        state: 'added',
        renamedFrom: null,
        moved: false,
        children: [],
      },
    ]);
    expect(first?.key).toBeTruthy();
    expect(keyDraft([{ ...first!, id: 'x', children: [] }])[0]?.key).toBe('x');
  });
});
