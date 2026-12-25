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
  });
});
