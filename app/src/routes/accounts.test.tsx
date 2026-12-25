import userEvent from '@testing-library/user-event';
import { screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import { db } from '@/mocks/db';
import { MOCK_ACCOUNTS } from '@/mocks/members';
import { renderRouterApp } from '@/test/router-test-utils';

describe('/accounts (issue #348)', () => {
  it('sends anyone but an administrator back to the projects', async () => {
    renderRouterApp('/accounts');
    expect(
      await screen.findByRole('heading', { name: /Distributed Consensus/i }),
    ).toBeInTheDocument();
    expect(screen.queryByRole('link', { name: 'Accounts' })).not.toBeInTheDocument();
  });

  it('lets an administrator create an account and hand over its one-time link', async () => {
    db.isAdmin = true;
    const user = userEvent.setup();
    renderRouterApp('/accounts');
    const list = await screen.findByRole('list', { name: 'Accounts' });
    expect(within(list).getAllByRole('listitem')).toHaveLength(1 + MOCK_ACCOUNTS.length);

    const name = 'Maria Konstantinopoulou-Vanderbilt';
    const email = 'maria.konstantinopoulou-vanderbilt@faculty.example.org';
    await user.type(screen.getByRole('textbox', { name: 'Name' }), name);
    await user.type(screen.getByRole('textbox', { name: 'E-mail' }), email);
    await user.click(screen.getByRole('button', { name: 'Create account' }));

    const link = await screen.findByRole('textbox', { name: `Password link for ${email}` });
    const token = [...db.links.keys()][0]!;
    expect(link).toHaveValue(`${window.location.origin}/app/join#${token}`);
    expect(db.links.get(token)).toMatchObject({ kind: 'password', email });
    await waitFor(() =>
      expect(within(list).getAllByRole('listitem')).toHaveLength(2 + MOCK_ACCOUNTS.length),
    );

    await user.type(screen.getByRole('textbox', { name: 'Name' }), 'Again');
    await user.type(screen.getByRole('textbox', { name: 'E-mail' }), email);
    await user.click(screen.getByRole('button', { name: 'Create account' }));
    expect(await screen.findByRole('alert')).toHaveTextContent(
      'An account with this e-mail exists.',
    );
  });

  it('deactivates after a confirmation, never the administrator themselves, and makes password links', async () => {
    db.isAdmin = true;
    const user = userEvent.setup();
    renderRouterApp('/accounts');
    const grace = MOCK_ACCOUNTS[0]!;
    const own = await screen.findByRole('switch', { name: 'Ada Researcher can sign in' });
    expect(own).toHaveAttribute('aria-disabled', 'true');
    // The switch keeps its own state for styling: a tooltip trigger on the switch itself wrote
    // `data-state="closed"` over it, and an active account's switch lost its track colour.
    expect(own).toHaveAttribute('data-state', 'checked');
    await user.click(own);
    expect(own).toBeChecked();

    await user.click(screen.getByRole('switch', { name: `${grace.displayName} can sign in` }));
    await user.click(await screen.findByRole('button', { name: 'Deactivate' }));
    await waitFor(() =>
      expect(
        screen.getByRole('switch', { name: `${grace.displayName} can sign in` }),
      ).not.toBeChecked(),
    );
    expect(db.deactivatedAccounts.has(grace.userId)).toBe(true);
    expect(screen.getByRole('switch', { name: `${grace.displayName} can sign in` })).toHaveAttribute(
      'data-state',
      'unchecked',
    );
    // A deactivated account gets no password link.
    await user.click(
      screen.getByRole('button', { name: `New password link for ${grace.displayName}` }),
    );
    expect(db.links.size).toBe(0);

    await user.click(screen.getByRole('switch', { name: `${grace.displayName} can sign in` }));
    await waitFor(() => expect(db.deactivatedAccounts.has(grace.userId)).toBe(false));
    await user.click(
      screen.getByRole('button', { name: `New password link for ${grace.displayName}` }),
    );
    expect(
      await screen.findByRole('textbox', { name: `Password link for ${grace.email}` }),
    ).toBeInTheDocument();
  });
});
