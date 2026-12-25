import userEvent from '@testing-library/user-event';
import { screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import type { AccessRequest } from '@/api/types';
import { db } from '@/mocks/db';
import { MOCK_ACCOUNTS } from '@/mocks/members';
import { renderRouterApp } from '@/test/router-test-utils';

const SCRIPT = '<img src=x onerror="window.__pwned=1"><script>window.__pwned=1</script>';

function request(over: Partial<AccessRequest> & { email: string }): AccessRequest {
  return {
    id: crypto.randomUUID(),
    displayName: 'Jana Nováková',
    note: null,
    status: 'new',
    createdAt: '2026-12-25T10:00:00Z',
    ...over,
  };
}

describe('/accounts: access requests (issue #355)', () => {
  it('approves (with the one-time link), dismisses and deletes, and shows stored text as text', async () => {
    db.isAdmin = true;
    db.accessRequests = [
      request({
        email: 'jana.novakova@mail.muni.cz',
        displayName: 'Jana Nováková-Šťastná z Hradce Králové a Lounů',
        note: SCRIPT,
        createdAt: '2026-12-25T11:00:00Z',
      }),
      request({ email: 'petr.ruzicka@fi.muni.cz', displayName: 'Petr Růžička' }),
      request({ email: MOCK_ACCOUNTS[0]!.email, displayName: 'Has An Account' }),
      request({
        email: 'old@muni.cz',
        displayName: 'Old Dismissed',
        status: 'dismissed',
        decidedAt: '2026-12-24T10:00:00Z',
      }),
    ];
    const user = userEvent.setup();
    renderRouterApp('/accounts');

    const list = await screen.findByRole('list', { name: 'Access requests' });
    expect(within(list).getAllByRole('listitem')).toHaveLength(3);
    expect(screen.getByLabelText('3 new')).toBeInTheDocument();
    // The note is text on the page, not markup.
    expect(within(list).getByText(SCRIPT)).toBeInTheDocument();
    expect(list.querySelector('img, script')).toBeNull();
    expect((window as unknown as { __pwned?: number }).__pwned).toBeUndefined();

    await user.click(
      within(list).getByRole('button', {
        name: 'Approve Jana Nováková-Šťastná z Hradce Králové a Lounů',
      }),
    );
    const link = await screen.findByRole('textbox', {
      name: 'Password link for jana.novakova@mail.muni.cz',
    });
    const token = [...db.links.keys()][0]!;
    expect(link).toHaveValue(`${window.location.origin}/app/join#${token}`);
    await waitFor(() => expect(within(list).getAllByRole('listitem')).toHaveLength(2));
    expect(
      within(screen.getByRole('list', { name: 'Accounts' })).getByText(
        'jana.novakova@mail.muni.cz',
      ),
    ).toBeInTheDocument();

    // An address that has an account by then: approved with it, no new link.
    await user.click(within(list).getByRole('button', { name: 'Approve Has An Account' }));
    expect(
      await screen.findByText(`${MOCK_ACCOUNTS[0]!.email} has an account already.`),
    ).toBeInTheDocument();
    expect(db.links.size).toBe(1);

    await user.click(within(list).getByRole('button', { name: 'Dismiss Petr Růžička' }));
    await waitFor(() => expect(within(list).getAllByRole('listitem')).toHaveLength(1));
    expect(within(list).getByText('No new requests.')).toBeInTheDocument();

    await user.click(screen.getByRole('radio', { name: 'All' }));
    expect(within(list).getAllByRole('listitem')).toHaveLength(4);
    expect(within(list).getAllByRole('img', { name: /^Approved/ })).toHaveLength(2);
    expect(within(list).getAllByRole('img', { name: /^Dismissed/ })).toHaveLength(2);
    expect(
      within(list).queryByRole('button', { name: /^Delete the request from Has An Account/ }),
    ).not.toBeInTheDocument();

    await user.click(
      within(list).getByRole('button', { name: 'Delete the request from Old Dismissed' }),
    );
    await user.click(await screen.findByRole('button', { name: 'Delete' }));
    await waitFor(() => expect(within(list).getAllByRole('listitem')).toHaveLength(3));
    expect(db.accessRequests.some((r) => r.email === 'old@muni.cz')).toBe(false);
  });

  it('deletes a flood of requests at once, never an approved one', async () => {
    db.isAdmin = true;
    db.accessRequests = [
      ...Array.from({ length: 30 }, (_, i) =>
        request({ email: `flood${i}@muni.cz`, displayName: `Flood ${i}` }),
      ),
      request({
        email: 'kept@muni.cz',
        displayName: 'Kept',
        status: 'approved',
        decidedAt: '2026-12-24T10:00:00Z',
      }),
    ];
    const user = userEvent.setup();
    renderRouterApp('/accounts');
    await screen.findByRole('list', { name: 'Access requests' });
    await user.click(screen.getByRole('button', { name: 'Delete 30 requests' }));
    await user.click(await screen.findByRole('button', { name: 'Delete' }));
    await waitFor(() => expect(db.accessRequests.map((r) => r.email)).toEqual(['kept@muni.cz']));
  });

  it('counts the new requests on the way to the accounts screen', async () => {
    db.isAdmin = true;
    db.accessRequests = Array.from({ length: 100 }, (_, i) =>
      request({ email: `student${i}@muni.cz`, displayName: `Student ${i}` }),
    );
    renderRouterApp('/');
    expect(
      await screen.findByRole('link', { name: 'Accounts, 100 new access requests' }),
    ).toBeInTheDocument();
  });

  it('shows no section without requests', async () => {
    db.isAdmin = true;
    renderRouterApp('/accounts');
    await screen.findByRole('list', { name: 'Accounts' });
    expect(screen.queryByRole('list', { name: 'Access requests' })).not.toBeInTheDocument();
  });
});
