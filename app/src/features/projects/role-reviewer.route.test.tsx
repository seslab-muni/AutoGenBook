import { screen, waitFor } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import { db } from '@/mocks/db';
import { renderRouterApp } from '@/test/router-test-utils';

// One test per file: it mounts the manuscript chunk (see `manuscript-sheet-readonly.route.test.tsx`).
const LONG = { timeout: 10000 };

describe('Studio as a reviewer (issue #341)', () => {
  it('comments and asks the copilot, but changes neither the text nor the outline', async () => {
    db.setRole('book-reinforcement-learning', 'reviewer');
    renderRouterApp('/p/book-reinforcement-learning?node=rl-sec-1-1');

    expect(
      await screen.findByRole(
        'heading',
        { level: 1, name: /Policy Iteration & Monotonic Improvement/ },
        LONG,
      ),
    ).toBeInTheDocument();
    expect(screen.getByRole('img', { name: 'Your role: Reviewer' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /^Run$/ })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Add chapter' })).not.toBeInTheDocument();
    await waitFor(() => expect(screen.getByRole('radio', { name: 'Source' })).toBeEnabled(), LONG);
    // May comment and ask the copilot to revise or proofread.
    expect(
      await screen.findByRole('button', { name: 'Comment on the whole section' }, LONG),
    ).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Copilot' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Proofread' })).toBeInTheDocument();
    // May not lock content or change the chapter's options.
    expect(
      screen.queryByRole('button', { name: /Lock content|Unlock content/ }),
    ).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Chapter options' })).not.toBeInTheDocument();
  }, 30000);
});
