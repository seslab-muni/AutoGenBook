import { describe, expect, it } from 'vitest';

import {
  DOT_BELOW,
  HIDE_BELOW,
  rowFit,
  SLOT_NARROW_BELOW,
  statusBadgeWidth,
  stepAtLeast,
} from './row-fit';

const plain = { sectionNumber: '1', contentLocked: false, countBadges: 0, hasScopePill: false };

describe('rowFit (issue #259)', () => {
  it('turns the status into a dot before the page budget gives way', () => {
    const fit = rowFit(plain);
    expect(fit.dotBelow).toBeGreaterThan(fit.pagesBelow);
  });

  it('asks for more line width the more the row holds: a deeper number, a lock, counts, a scope pill', () => {
    const base = rowFit(plain).pagesBelow;
    // A dense row's number shares its line; a normal row's has the first line to itself.
    expect(rowFit({ ...plain, sectionNumber: '1.1.1.1.1' }, 'dense').pagesBelow).toBeGreaterThan(
      rowFit(plain, 'dense').pagesBelow,
    );
    expect(rowFit({ ...plain, sectionNumber: '1.1.1.1.1' }).pagesBelow).toBe(base);
    expect(rowFit({ ...plain, contentLocked: true }).pagesBelow).toBeGreaterThan(base);
    expect(rowFit({ ...plain, countBadges: 2 }).pagesBelow).toBeGreaterThan(
      rowFit({ ...plain, countBadges: 1 }).pagesBelow,
    );
    expect(rowFit({ ...plain, hasScopePill: true }).pagesBelow).toBeGreaterThan(base);
  });

  it('a normal row keeps its badge as long as its own words fit (issue #310)', () => {
    const short = rowFit({ ...plain, statusWidth: statusBadgeWidth('2 major', true) });
    const long = rowFit({ ...plain, statusWidth: statusBadgeWidth('Review ready') });
    expect(short.dotBelow).toBeLessThan(long.dotBelow);
    expect(short.pagesBelow).toBe(long.pagesBelow);
    expect(statusBadgeWidth('Review ready')).toBe(88);
  });

  it('rounds up to a listed width, so a row compacts early rather than late', () => {
    expect(stepAtLeast(161)).toBe(180);
    expect(stepAtLeast(180)).toBe(180);
    expect(stepAtLeast(10)).toBe(160);
    expect(stepAtLeast(9999)).toBe(440);
    expect(HIDE_BELOW[stepAtLeast(201)]).toBe('@max-[220px]:hidden');
    expect(DOT_BELOW[220]).toBe('@max-[220px]:inline-block');
    expect(SLOT_NARROW_BELOW[220]).toBe('@max-[220px]:w-[4.75rem]');
  });
});
