import userEvent from '@testing-library/user-event';
import { screen, waitFor } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import { shareWithMockUser } from '@/mocks/members';
import { renderRouterApp } from '@/test/router-test-utils';

const LONG = { timeout: 10000 };

describe('Leaving a project from the studio (issue #341)', () => {
  it('takes the member back to the hub, where the project is gone', async () => {
    const user = userEvent.setup();
    shareWithMockUser('book-geometric-deep-learning', 'editor');
    const { router } = renderRouterApp('/p/book-geometric-deep-learning');

    await user.click(await screen.findByRole('button', { name: 'Members' }, LONG));
    await user.click(await screen.findByRole('button', { name: 'Leave project' }, LONG));
    await user.click(await screen.findByRole('button', { name: 'Leave' }));

    await waitFor(() => expect(router.state.location.pathname).toBe('/'), LONG);
    expect(await screen.findByText(/2 projects/i, {}, LONG)).toBeInTheDocument();
  }, 30000);
});
