import userEvent from '@testing-library/user-event';
import { screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import { db } from '@/mocks/db';
import { MOCK_ACCOUNTS } from '@/mocks/members';
import { renderRouterApp } from '@/test/router-test-utils';

const LONG = { timeout: 10000 };
const PROJECT = 'book-consensus-quantum-2026';

describe('Handing a project over, seen by the former owner (issue #341)', () => {
  it('leaves them an editor: no add form, no controls on others, Leave on their own row', async () => {
    const user = userEvent.setup();
    const grace = MOCK_ACCOUNTS[0]!;
    db.members.set(PROJECT, [{ ...grace, role: 'editor', isActive: true, addedAt: db.now() }]);
    renderRouterApp(`/p/${PROJECT}`);

    await user.click(await screen.findByRole('button', { name: 'Members' }, LONG));
    await user.click(
      await screen.findByRole('button', { name: `Make ${grace.displayName} the owner` }, LONG),
    );
    await user.click(await screen.findByRole('button', { name: 'Make owner' }));

    const dialog = await screen.findByRole('dialog', { name: 'Members' });
    await waitFor(
      () =>
        expect(within(dialog).queryByRole('textbox', { name: 'E-mail' })).not.toBeInTheDocument(),
      LONG,
    );
    expect(within(dialog).queryByRole('combobox')).not.toBeInTheDocument();
    expect(within(dialog).queryByRole('button', { name: /^Remove / })).not.toBeInTheDocument();
    expect(within(dialog).getByRole('button', { name: 'Leave project' })).toBeInTheDocument();
    await user.keyboard('{Escape}');
    expect(await screen.findByRole('img', { name: 'Your role: Editor' }, LONG)).toBeInTheDocument();
  }, 30000);
});
