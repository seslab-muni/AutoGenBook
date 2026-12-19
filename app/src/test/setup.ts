import '@testing-library/jest-dom/vitest';
import { configure } from '@testing-library/react';
import { afterAll, afterEach, beforeAll, beforeEach } from 'vitest';

import { resetFakeRuns } from '@/mocks/fakeRun';
import { seedDatabase } from '@/mocks/fixtures';
import { server } from '@/mocks/server';
import { useOutlineDraftStore } from '@/stores/outline-draft-store';

/**
 * Testing Library's default `waitFor`/`findBy*` budget is 1000ms - comfortable in an idle
 * environment, but every implicit async query in the suite (not just the few spots with an
 * explicit `{ timeout }` override) shares that one global default, and a CI runner under load can
 * occasionally shave enough off a full render + MSW round trip to blow it even for an ordinary
 * page mount (`p.$projectId.runs.$runId.test.tsx`'s very first assertion has now failed this way
 * more than once - see issue #124 PR #125/#126/#127's investigation). Raising the default rather
 * than annotating individual assertions covers the whole suite against the same class of flake,
 * not just the handful of spots that have already been caught failing.
 */
configure({ asyncUtilTimeout: 5000 });

/**
 * Tests run as a 1440px-wide screen: a `min-width` query matches up to that, so the margin sits
 * beside the editor; a test of the narrow overlay overrides `matchMedia` itself. Replaces jsdom's
 * own `matchMedia` (jsdom >= 31), which answers for its 1024px window.
 */
window.matchMedia = (query: string) => ({
  matches: (() => {
    const min = /\(min-width:\s*(\d+)px\)/.exec(query);
    return min ? 1440 >= Number(min[1]) : false;
  })(),
  media: query,
  onchange: null,
  addListener: () => {},
  removeListener: () => {},
  addEventListener: () => {},
  removeEventListener: () => {},
  dispatchEvent: () => false,
});

/** jsdom has no Pointer Capture APIs; Radix's `Select` calls these on pointer/click events. */
if (typeof Element.prototype.hasPointerCapture !== 'function') {
  Element.prototype.hasPointerCapture = () => false;
}
if (typeof Element.prototype.setPointerCapture !== 'function') {
  Element.prototype.setPointerCapture = () => {};
}
if (typeof Element.prototype.releasePointerCapture !== 'function') {
  Element.prototype.releasePointerCapture = () => {};
}
if (typeof Element.prototype.scrollIntoView !== 'function') {
  Element.prototype.scrollIntoView = () => {};
}

/** jsdom has no `ResizeObserver`; Radix's `Select` measures its trigger/viewport with one. */
if (typeof window.ResizeObserver !== 'function') {
  window.ResizeObserver = class ResizeObserver {
    observe() {}
    unobserve() {}
    disconnect() {}
  };
}

/**
 * jsdom has no layout engine, so `Range.getClientRects()`/`getBoundingClientRect()` are
 * unimplemented; CodeMirror 6 (`SectionEditor`) calls these to measure cursor/selection
 * position on click and keyboard input.
 */
if (typeof document.createRange === 'function') {
  const range = document.createRange();
  if (typeof range.getClientRects !== 'function' || range.getClientRects().length === 0) {
    Range.prototype.getClientRects = function getClientRects(): DOMRectList {
      const list: DOMRectList = {
        length: 0,
        item: () => null,
        [Symbol.iterator]: function* (): ArrayIterator<DOMRect> {},
      };
      return list;
    };
  }
  Range.prototype.getBoundingClientRect = () => ({
    x: 0,
    y: 0,
    top: 0,
    left: 0,
    right: 0,
    bottom: 0,
    width: 0,
    height: 0,
    toJSON() {
      return this;
    },
  });
}

/** jsdom has no hit testing or window scrolling; ProseMirror (the editable Write view) asks for both on pointer input. */
if (typeof document.elementFromPoint !== 'function') {
  document.elementFromPoint = () => null;
}
window.scrollTo = () => {};

beforeAll(() => server.listen({ onUnhandledRequest: 'error' }));
beforeEach(() => seedDatabase());
afterEach(() => {
  server.resetHandlers();
  // Outline drafts live in a module store and settled proposals in localStorage: neither may leak
  // into the next test.
  useOutlineDraftStore.setState({ drafts: {} });
  window.localStorage.removeItem('autogenbook-settled-proposals');
  // Cancels any `driveFakeRun` timeline this test started but didn't wait out (a test that only
  // asserts a transient "queued"/"drafting" state, or one that failed/timed out mid-`waitFor`) -
  // otherwise its remaining real `setTimeout`s stay armed on the same queue every later test's
  // own timers (React Query's `refetchInterval` polling included) share, a source of CI-only
  // flakiness under load rather than a correctness issue for any one test.
  resetFakeRuns();
});
afterAll(() => server.close());
