import type { Locator } from '@playwright/test';

/**
 * Wait until every CSS animation inside `locator` (and the page's dialog overlay) has finished.
 *
 * A shadcn/ui dialog fades and zooms in (`animate-in fade-in-0 zoom-in-95`). axe read while that
 * runs sees the content still partly transparent over the black overlay and reports a blended
 * background (on CI: #f5f5f5, #eff1f3, #f3f5f7 behind `text-muted-foreground`, 4.1-4.3:1), although the
 * open dialog renders at full contrast. Scanning after the animations end is deterministic, unlike
 * a sleep.
 */
export async function settled(locator: Locator): Promise<void> {
  await locator.evaluate(async (el) => {
    const overlay = el.ownerDocument.querySelector('[data-slot="dialog-overlay"]');
    const animations = [
      ...el.getAnimations({ subtree: true }),
      ...(overlay ? overlay.getAnimations() : []),
    ];
    // An endless animation (a spinner) never finishes: only the finite ones are waited for.
    const finite = animations.filter((a) => a.effect?.getTiming().iterations !== Infinity);
    await Promise.all(finite.map((a) => a.finished.catch(() => undefined)));
  });
}
