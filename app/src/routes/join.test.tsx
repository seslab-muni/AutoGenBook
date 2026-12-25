import userEvent from '@testing-library/user-event';
import { screen, waitFor } from '@testing-library/react';
import { http } from 'msw';
import { afterEach, describe, expect, it } from 'vitest';

import { db } from '@/mocks/db';
import { MOCK_ACCOUNTS } from '@/mocks/members';
import { problemResponse } from '@/mocks/problem';
import { server } from '@/mocks/server';
import { renderRouterApp } from '@/test/router-test-utils';

const PROJECT = 'book-consensus-quantum-2026';

function openLink(token: string) {
  window.history.replaceState(null, '', `/join#${token}`);
  renderRouterApp('/join');
}

function signedOut() {
  server.use(
    http.get('*/api/v1/auth/me', () =>
      problemResponse(401, 'Not authenticated', '/api/v1/auth/me'),
    ),
  );
}

afterEach(() => {
  window.sessionStorage.clear();
  window.history.replaceState(null, '', '/');
});

describe('/join (issue #348)', () => {
  it('sets a password from a password link and keeps the token out of the address bar', async () => {
    db.links.set('tok-password', { kind: 'password', email: 'maria@example.org', userId: 'u-9' });
    signedOut();
    const user = userEvent.setup();
    openLink('tok-password');
    expect(await screen.findByRole('heading', { name: 'Set your password' })).toBeInTheDocument();
    expect(window.location.hash).toBe('');
    expect(screen.getByLabelText('Email')).toHaveValue('maria@example.org');

    await user.type(screen.getByLabelText('Password'), 'short');
    await user.click(screen.getByRole('button', { name: 'Set password' }));
    expect(db.links.has('tok-password')).toBe(true); // the browser refused it (minlength)

    await user.clear(screen.getByLabelText('Password'));
    await user.type(screen.getByLabelText('Password'), 'a long enough password');
    await user.click(screen.getByRole('button', { name: 'Set password' }));
    await waitFor(() => expect(db.links.has('tok-password')).toBe(false));
    expect(window.sessionStorage.length).toBe(0);
  });

  it('creates the account from an invite and opens the project', async () => {
    db.links.set('tok-invite', {
      kind: 'invite',
      email: 'new.person@example.org',
      projectId: PROJECT,
      role: 'reviewer',
    });
    signedOut();
    const user = userEvent.setup();
    openLink('tok-invite');
    expect(
      await screen.findByRole('heading', { name: /^Join Distributed Consensus/ }),
    ).toBeInTheDocument();
    expect(screen.getByText('Reviewer')).toBeInTheDocument();
    await user.type(screen.getByLabelText('Name'), 'A Person With A Rather Long Name');
    await user.type(screen.getByLabelText('Password'), 'a long enough password');
    await user.click(screen.getByRole('button', { name: 'Join' }));
    expect(
      await screen.findByRole('heading', {
        name: /Distributed Consensus & Quantum Fault Tolerance/i,
        level: 1,
      }),
    ).toBeInTheDocument();
  });

  it('asks an existing account to sign in first, and keeps the link across it', async () => {
    const grace = MOCK_ACCOUNTS[0]!;
    db.links.set('tok-existing', {
      kind: 'invite',
      email: grace.email,
      projectId: PROJECT,
      role: 'editor',
    });
    signedOut();
    const user = userEvent.setup();
    openLink('tok-existing');
    expect(await screen.findByText(/Sign in with that account to join/)).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Sign in' }));
    expect(await screen.findByLabelText('Password')).toBeInTheDocument();
    expect(window.sessionStorage.getItem('autogenbook.join-token')).toBe('tok-existing');
  });

  it('says a used or unknown link no longer works', async () => {
    openLink('tok-unknown');
    expect(
      await screen.findByRole('heading', { name: 'This link no longer works' }),
    ).toBeInTheDocument();
  });
});
