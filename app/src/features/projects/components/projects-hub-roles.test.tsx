import userEvent from '@testing-library/user-event';
import { screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import { shareWithMockUser } from '@/mocks/members';
import { renderRouterApp } from '@/test/router-test-utils';

describe('ProjectsHub by role (issue #341)', () => {
  it('lists shared projects apart, with the role, and offers Leave instead of Delete', async () => {
    const user = userEvent.setup();
    shareWithMockUser('book-geometric-deep-learning', 'reader');
    renderRouterApp('/');

    const shared = await screen.findByRole('region', { name: 'Shared with me' });
    const mine = screen.getByRole('region', { name: 'My projects' });
    expect(within(shared).getByRole('img', { name: 'Your role: Reader' })).toBeInTheDocument();
    expect(within(shared).getAllByRole('heading', { level: 3 })).toHaveLength(1);
    expect(within(mine).getAllByRole('heading', { level: 3 })).toHaveLength(2);

    await user.click(within(shared).getByRole('button', { name: 'Project actions' }));
    expect(screen.queryByRole('menuitem', { name: /Delete/ })).not.toBeInTheDocument();
    expect(screen.queryByRole('menuitem', { name: /Duplicate/ })).not.toBeInTheDocument();
    await user.click(screen.getByRole('menuitem', { name: /Leave/ }));
    await user.click(await screen.findByRole('button', { name: 'Leave' }));

    await waitFor(() =>
      expect(screen.queryByRole('region', { name: 'Shared with me' })).not.toBeInTheDocument(),
    );
    expect(screen.getByText(/2 projects/i)).toBeInTheDocument();
    // The card is gone with its menu: the focus goes to the header's search.
    expect(screen.getByRole('button', { name: 'Search', exact: true })).toHaveFocus();
  });

  it('uses no sections when all projects are of one kind', async () => {
    renderRouterApp('/');
    expect(await screen.findByText(/3 projects/i)).toBeInTheDocument();
    expect(screen.queryByRole('region', { name: 'My projects' })).not.toBeInTheDocument();
    expect(screen.queryByRole('region', { name: 'Shared with me' })).not.toBeInTheDocument();
  });

  it('shows only "Shared with me" to someone who owns nothing', async () => {
    for (const id of [
      'book-consensus-quantum-2026',
      'book-reinforcement-learning',
      'book-geometric-deep-learning',
    ]) {
      shareWithMockUser(id, 'reviewer');
    }
    renderRouterApp('/');
    const shared = await screen.findByRole('region', { name: 'Shared with me' });
    expect(within(shared).getAllByRole('heading', { level: 3 })).toHaveLength(3);
    expect(screen.queryByRole('region', { name: 'My projects' })).not.toBeInTheDocument();
  });
});
