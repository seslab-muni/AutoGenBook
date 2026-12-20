import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';

import { renderRouterApp } from '@/test/router-test-utils';

// Its own file, like `manuscript-sheet-blocker.route.test.tsx` (CodeMirror per test file).
const LONG = { timeout: 10000 };

describe('Brief from the outline with unsaved edits (routed, MSW-backed)', () => {
  it("opening the open section's brief is not leaving it: no unsaved-edits prompt", async () => {
    const user = userEvent.setup();
    renderRouterApp('/p/book-reinforcement-learning?node=rl-sec-1-1');
    await screen.findByRole(
      'heading',
      { level: 1, name: /Policy Iteration & Monotonic Improvement/ },
      LONG,
    );

    await user.click(await screen.findByRole('radio', { name: 'Source' }, LONG));
    const editor = await waitFor(() => {
      const el = document.querySelector('.cm-content');
      if (!el) throw new Error('editor not mounted yet');
      return el;
    }, LONG);
    await user.click(editor);
    await user.keyboard('x');

    // Still dirty (well under the save debounce): the same section's Brief action opens its options.
    const row = await screen.findByRole(
      'treeitem',
      { name: /Policy Iteration & Monotonic Improvement/ },
      LONG,
    );
    await user.click(within(row).getByRole('button', { name: 'Brief' }));

    const popover = await screen.findByRole('dialog', { name: 'Chapter options' }, LONG);
    expect(within(popover).getByRole('textbox', { name: 'Brief' })).toBeInTheDocument();
    expect(screen.queryByRole('alertdialog')).toBeNull();
    expect(document.querySelector('.cm-content')?.textContent).toContain('x');
  }, 20000);
});
