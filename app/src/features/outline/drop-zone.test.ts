import { describe, expect, it } from 'vitest';

import { AUTO_SCROLL_EDGE_PX, autoScrollStep, CHILD_OFFSET_PX, dropZone } from './drop-zone';

const row = { height: 28, iconStart: 36 };

describe('dropZone (issue #294)', () => {
  it('splits the row in halves: the upper half drops before it, the lower half after it', () => {
    expect(dropZone({ ...row, x: 10, y: 0 })).toBe('before');
    expect(dropZone({ ...row, x: 10, y: 13.9 })).toBe('before');
    expect(dropZone({ ...row, x: 10, y: 14 })).toBe('after');
    expect(dropZone({ ...row, x: 10, y: 27 })).toBe('after');
  });

  it('in the lower half, right of the target icon goes in as its child; the upper half never does', () => {
    const into = row.iconStart + CHILD_OFFSET_PX;
    expect(dropZone({ ...row, x: into - 1, y: 20 })).toBe('after');
    expect(dropZone({ ...row, x: into, y: 20 })).toBe('inside');
    expect(dropZone({ ...row, x: 300, y: 20 })).toBe('inside');
    expect(dropZone({ ...row, x: 300, y: 5 })).toBe('before');
  });

  it('below an open section with sub-sections, the lower half goes in first, wherever the pointer is', () => {
    expect(dropZone({ ...row, x: 0, y: 20, open: true })).toBe('first');
    expect(dropZone({ ...row, x: 300, y: 20, open: true })).toBe('first');
    expect(dropZone({ ...row, x: 0, y: 5, open: true })).toBe('before');
  });
});

describe('autoScrollStep', () => {
  it('scrolls up near the top, down near the bottom, faster at the edge, and not in between', () => {
    expect(autoScrollStep(0, 400)).toBeLessThan(autoScrollStep(AUTO_SCROLL_EDGE_PX / 2, 400));
    expect(autoScrollStep(AUTO_SCROLL_EDGE_PX / 2, 400)).toBeLessThan(0);
    expect(autoScrollStep(200, 400)).toBe(0);
    expect(autoScrollStep(400 - AUTO_SCROLL_EDGE_PX / 2, 400)).toBeGreaterThan(0);
    expect(autoScrollStep(400, 400)).toBeGreaterThan(
      autoScrollStep(400 - AUTO_SCROLL_EDGE_PX / 2, 400),
    );
  });
});
