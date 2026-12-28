import { act, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';

import { useEditorStore } from '@/stores/editor-store';
import { useUiStore } from '@/stores/ui-store';
import { renderRouterApp } from '@/test/router-test-utils';
import { setViewportWidth } from '@/test/viewport';

const NODE_URL = '/p/book-reinforcement-learning?node=rl-sec-1-1';
const LONG = { timeout: 15000 };

const row = (name: 'outline' | 'margin') =>
  document.querySelector<HTMLElement>(`[data-pane-header="${name}"]`)!;

const OriginalResizeObserver = globalThis.ResizeObserver;

beforeEach(() => {
  setViewportWidth(1440);
  useEditorStore.setState({ view: 'source' });
  useUiStore.setState({ outlineOpen: true, marginOpen: true, rightOverlayOpen: false });
});

afterEach(() => {
  globalThis.ResizeObserver = OriginalResizeObserver;
});

describe('the side panes have one header row each (#504)', () => {
  it("puts the margin's filter and actions on the row of its close button, the close button last", async () => {
    renderRouterApp(NODE_URL);
    const filter = await screen.findByLabelText('Filter margin cards', {}, LONG);
    const margin = row('margin');
    expect(margin).toContainElement(filter);
    const buttons = within(margin).getAllByRole('button');
    expect(buttons.at(-1)).toHaveAccessibleName('Close right pane');
    expect(within(margin).getByRole('button', { name: /^Show resolved/ })).toBeInTheDocument();
    // No second band: the margin's own top row is gone.
    expect(
      document.querySelectorAll('[data-pane-header="margin"] [data-margin-header]'),
    ).toHaveLength(1);
    // The filter is one tab stop: from an option, Tab leaves it for the actions after it.
    const user = userEvent.setup();
    const options = within(filter).getAllByRole('radio');
    act(() => options[0]!.focus());
    await user.tab();
    expect(options).not.toContain(document.activeElement);
    expect(document.activeElement).toHaveAccessibleName(/^Show resolved/);
  }, 30000);

  it('shows the filter as icons named in tooltips where the row is narrow, in the same order', async () => {
    // Every observer and what it observes: the header's own is told the width.
    const observers: { callback: ResizeObserverCallback; targets: Element[] }[] = [];
    globalThis.ResizeObserver = class {
      private readonly entry: { callback: ResizeObserverCallback; targets: Element[] };
      constructor(callback: ResizeObserverCallback) {
        this.entry = { callback, targets: [] };
        observers.push(this.entry);
      }
      observe(target: Element) {
        this.entry.targets.push(target);
      }
      unobserve() {}
      disconnect() {
        this.entry.targets = [];
      }
    } as unknown as typeof ResizeObserver;
    const report = (width: number) => {
      const host = document.querySelector('[data-margin-header]')!.parentElement!;
      for (const { callback, targets } of observers) {
        if (targets.includes(host)) {
          callback([{ contentRect: { width } } as ResizeObserverEntry], {} as ResizeObserver);
        }
      }
    };
    renderRouterApp(NODE_URL);
    const filter = await screen.findByLabelText('Filter margin cards', {}, LONG);
    act(() => report(240));
    const options = within(filter).getAllByRole('radio');
    expect(options.map((option) => option.getAttribute('aria-label'))).toEqual([
      'All',
      'Comments',
      'Suggestions',
      'Review',
    ]);
    expect(options.every((option) => option.textContent === '')).toBe(true);
    const user = userEvent.setup();
    await user.hover(options[1]!);
    expect(await screen.findByRole('tooltip')).toHaveTextContent('Comments');
    act(() => report(480));
    expect(within(filter).getByRole('radio', { name: 'Comments' })).toHaveTextContent('Comments');
  }, 30000);

  it('gives the outline a close button at the end of its own header row, and its rail brings it back', async () => {
    const user = userEvent.setup();
    renderRouterApp(NODE_URL);
    await waitFor(() => expect(row('outline')).not.toBeNull(), LONG);
    const buttons = within(row('outline')).getAllByRole('button');
    expect(buttons.at(-1)).toHaveAccessibleName('Hide outline pane');
    await user.click(buttons.at(-1)!);
    expect(useUiStore.getState().outlineOpen).toBe(false);
    expect(screen.queryByRole('navigation', { name: 'Outline' })).not.toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Show outline pane' }));
    expect(useUiStore.getState().outlineOpen).toBe(true);
  }, 30000);

  it('keeps the close row when the margin shows nothing (no section): the close button alone', async () => {
    renderRouterApp('/p/book-reinforcement-learning');
    await waitFor(() => expect(row('margin')).not.toBeNull(), LONG);
    expect(within(row('margin')).getAllByRole('button')).toHaveLength(1);
    expect(screen.getAllByText('No section selected').length).toBeGreaterThan(0);
  }, 30000);
});
