import { act, render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { TooltipProvider } from '@/components/ui/tooltip';

import { FORMAT_IDS, type FormatId, type FormatState, type FormatTarget } from './format-ids';
import { FORMAT_GROUPS, visibleCount } from './format-layout';
import { FormatToolbar } from './format-toolbar';

/** A target whose state the test sets; `run` records what ran. */
function fakeTarget(initial: Partial<FormatState> = {}) {
  let state: FormatState = {
    can: new Set(FORMAT_IDS),
    active: new Set(),
    heading: 0,
    ...initial,
  };
  const listeners = new Set<() => void>();
  const run = vi.fn<(id: FormatId) => boolean>(() => true);
  const target: FormatTarget = {
    view: 'write',
    state: () => state,
    run,
    subscribe: (listener) => {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
  };
  return {
    target,
    run,
    set(next: Partial<FormatState>) {
      state = { ...state, ...next };
      act(() => {
        for (const listener of listeners) listener();
        vi.runOnlyPendingTimers();
      });
    },
  };
}

function renderToolbar(props: Partial<React.ComponentProps<typeof FormatToolbar>> = {}) {
  const fake = fakeTarget();
  render(
    <TooltipProvider>
      <FormatToolbar target={fake.target} disabledReason={null} headingCount={3} {...props} />
    </TooltipProvider>,
  );
  return fake;
}

const toolbar = () => screen.getByRole('toolbar', { name: 'Formatting' });

beforeEach(() => {
  // (requestAnimationFrame batches the toolbar's reads: run by the fake timers.)
  vi.useFakeTimers({ shouldAdvanceTime: true, toFake: ['requestAnimationFrame', 'setTimeout'] });
});

afterEach(() => {
  vi.useRealTimers();
});

describe('the formatting toolbar', () => {
  it('shows the controls in their order, each named, with its key in the tooltip', async () => {
    renderToolbar();
    const names = within(toolbar())
      .getAllByRole('button')
      .map((button) => button.getAttribute('aria-label'));
    expect(names).toEqual([
      'Bold',
      'Italic',
      'Heading',
      'Bullet list',
      'Numbered list',
      'Quote',
      'Insert citation',
      'Inline formula',
      'Display formula',
      'Table',
      'Link',
      'Inline code',
      'Undo',
      'Redo',
    ]);
    expect(screen.getByRole('button', { name: 'Bold' })).toHaveAttribute(
      'aria-keyshortcuts',
      'Control+B',
    );
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    await user.hover(screen.getByRole('button', { name: 'Bold' }));
    expect(await screen.findByRole('tooltip')).toHaveTextContent('BoldCtrl+B');
  });

  it('runs the command of a pressed button, and shows pressed what the selection is in', async () => {
    const fake = renderToolbar();
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    const bold = screen.getByRole('button', { name: 'Bold' });
    expect(bold).toHaveAttribute('aria-pressed', 'false');
    await user.click(bold);
    expect(fake.run).toHaveBeenCalledWith('editor.bold');
    fake.set({ active: new Set(['editor.bold', 'editor.bulletList']) });
    expect(bold).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByRole('button', { name: 'Bullet list' })).toHaveAttribute(
      'aria-pressed',
      'true',
    );
    // Insert actions are not toggles.
    expect(screen.getByRole('button', { name: 'Table' })).not.toHaveAttribute('aria-pressed');
  });

  it('is one tab stop, moved through with the arrow keys, Home and End', async () => {
    render(
      <TooltipProvider>
        <button type="button">before</button>
        <FormatToolbar target={fakeTarget().target} disabledReason={null} headingCount={3} />
        <button type="button">after</button>
      </TooltipProvider>,
    );
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    screen.getByRole('button', { name: 'before' }).focus();
    await user.tab();
    expect(screen.getByRole('button', { name: 'Bold' })).toHaveFocus();
    await user.keyboard('{ArrowRight}');
    expect(screen.getByRole('button', { name: 'Italic' })).toHaveFocus();
    await user.keyboard('{End}');
    expect(screen.getByRole('button', { name: 'Redo' })).toHaveFocus();
    await user.keyboard('{Home}');
    expect(screen.getByRole('button', { name: 'Bold' })).toHaveFocus();
    await user.tab();
    expect(screen.getByRole('button', { name: 'after' })).toHaveFocus();
  });

  it('keeps every control focusable but inert when the section cannot be formatted, and says why on a press', async () => {
    const fake = renderToolbar({ disabledReason: 'Not while a run is writing this section.' });
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    const buttons = within(toolbar()).getAllByRole('button');
    for (const button of buttons) {
      expect(button).toHaveAttribute('aria-disabled', 'true');
      expect(button).not.toBeDisabled();
    }
    await user.click(screen.getByRole('button', { name: 'Bold' }));
    expect(fake.run).not.toHaveBeenCalled();
    // A press - a tap on a touch screen, where nothing hovers - shows the reason.
    expect(await screen.findByRole('tooltip')).toHaveTextContent(
      'Not while a run is writing this section.',
    );
  });

  it('disables only what does not apply at the selection, with its own reason', async () => {
    const fake = renderToolbar({ reasons: { 'editor.cite': 'No source to cite here.' } });
    fake.set({
      can: new Set(FORMAT_IDS.filter((id) => id !== 'editor.cite' && id !== 'editor.undo')),
    });
    expect(screen.getByRole('button', { name: 'Insert citation' })).toHaveAttribute(
      'aria-disabled',
      'true',
    );
    expect(screen.getByRole('button', { name: 'Bold' })).not.toHaveAttribute('aria-disabled');
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    // The keyboard reaches it and Enter shows its reason.
    screen.getByRole('button', { name: 'Undo' }).focus();
    await user.keyboard('{Enter}');
    expect(fake.run).not.toHaveBeenCalledWith('editor.undo');
    expect(await screen.findByRole('tooltip')).toHaveTextContent('Nothing to undo.');
  });

  it("offers the paragraph and the section's own heading levels only", async () => {
    const fake = renderToolbar({ headingCount: 2 });
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    await user.click(screen.getByRole('button', { name: 'Heading' }));
    const menu = await screen.findByRole('menu');
    expect(
      within(menu)
        .getAllByRole('menuitemradio')
        .map((item) => item.textContent),
    ).toEqual(['ParagraphCtrl+Shift+0', 'Heading 1Ctrl+Shift+1', 'Heading 2Ctrl+Shift+2']);
    expect(within(menu).getByRole('menuitemradio', { name: /Paragraph/ })).toHaveAttribute(
      'aria-checked',
      'true',
    );
    await user.click(within(menu).getByRole('menuitemradio', { name: /Heading 2/ }));
    expect(fake.run).toHaveBeenCalledWith('editor.heading2');
  });

  it('gives the focus back to the menu button when a menu closes without a choice', async () => {
    renderToolbar();
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    const heading = screen.getByRole('button', { name: 'Heading' });
    heading.focus();
    await user.keyboard('{Enter}');
    await screen.findByRole('menu');
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('menu')).toBeNull();
    expect(heading).toHaveFocus();
  });

  it('says why there is no heading in a list', async () => {
    const fake = renderToolbar();
    fake.set({ heading: null, can: new Set(['editor.bold']) });
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    await user.click(screen.getByRole('button', { name: 'Heading' }));
    expect(screen.queryByRole('menu')).toBeNull();
    expect(await screen.findByRole('tooltip')).toHaveTextContent(/not in lists, quotes or code/);
  });
});

describe('the formatting toolbar when narrow', () => {
  it('fits all controls when there is room, and leaves room for "More" when not', () => {
    const total = FORMAT_GROUPS.flat().length;
    expect(visibleCount(Number.POSITIVE_INFINITY, 32)).toBe(total);
    expect(visibleCount(1000, 32)).toBe(total);
    // 14 controls, 3 separators, the gaps between them: 14*32 + 3*9 + 16*2 = 507.
    expect(visibleCount(507, 32)).toBe(total);
    expect(visibleCount(506, 32)).toBeLessThan(total);
    // Two marks, a separator, the heading menu, then "More": 4*32 + 9 + 4*2 = 145.
    expect(visibleCount(145, 32)).toBe(3);
    expect(visibleCount(144, 32)).toBe(2);
    // A finger's 40 px controls fit fewer.
    expect(visibleCount(507, 40)).toBeLessThan(visibleCount(507, 32));
  });

  it('puts what does not fit into "More", in the same order, running it from there', async () => {
    const original = globalThis.ResizeObserver;
    let report: ((width: number) => void) | null = null;
    globalThis.ResizeObserver = class {
      constructor(callback: ResizeObserverCallback) {
        report = (width) =>
          callback(
            [{ contentRect: { width } } as ResizeObserverEntry],
            this as unknown as ResizeObserver,
          );
      }
      observe() {}
      unobserve() {}
      disconnect() {}
    } as unknown as typeof ResizeObserver;
    try {
      const fake = renderToolbar();
      act(() => report!(300));
      const shown = within(toolbar())
        .getAllByRole('button')
        .map((button) => button.getAttribute('aria-label'));
      expect(shown.at(-1)).toBe('More formatting');
      expect(shown).not.toContain('Redo');
      const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
      await user.click(screen.getByRole('button', { name: 'More formatting' }));
      const menu = await screen.findByRole('menu');
      const items = within(menu)
        .getAllByRole('menuitem')
        .map((item) => item.getAttribute('data-format'));
      expect(items.at(-1)).toBe('editor.redo');
      expect(items.at(-2)).toBe('editor.undo');
      // A toggle stays a toggle in the menu, checked while the selection is in its formatting.
      fake.set({ active: new Set(['editor.code']) });
      expect(within(menu).getByRole('menuitemcheckbox', { name: /Inline code/ })).toHaveAttribute(
        'aria-checked',
        'true',
      );
      await user.click(within(menu).getByRole('menuitem', { name: /Table/ }));
      expect(fake.run).toHaveBeenCalledWith('editor.table');
    } finally {
      globalThis.ResizeObserver = original;
    }
  });
});
