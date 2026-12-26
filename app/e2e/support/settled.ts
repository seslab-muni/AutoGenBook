import type { Locator } from '@playwright/test';

/**
 * Wait until every finite CSS animation on `locator`'s page has finished: the dialog's own, its
 * overlay's, anything else axe would scan.
 *
 * A shadcn/ui dialog fades and zooms in (`animate-in fade-in-0 zoom-in-95`). axe read while that
 * runs sees the content still partly transparent over the black overlay and reports a blended
 * background (on CI: #f5f5f5, #eff1f3, #f3f5f7 behind `text-muted-foreground`, 4.1-4.3:1), although the
 * open dialog renders at full contrast. Scanning after the animations end is deterministic, unlike
 * a sleep.
 */
export async function settled(locator: Locator): Promise<void> {
  // Every animation of the document, as axe scans the whole page (a menu still fading out, a
  // nested dialog's or a sheet's overlay), except those that never end (`animate-spin`): waiting
  // on one of those would hang until the test's timeout (#425 review).
  await locator.evaluate(async (el) => {
    const finite = el.ownerDocument
      .getAnimations()
      .filter((animation) => animation.effect?.getComputedTiming().endTime !== Infinity);
    await Promise.all(finite.map((animation) => animation.finished.catch(() => undefined)));
  });
}
