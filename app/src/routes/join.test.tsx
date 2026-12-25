import userEvent from '@testing-library/user-event';
import { screen, waitFor } from '@testing-library/react';
import { http } from 'msw';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { router as appRouter } from '@/app/router';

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

  it('forgets a dead link, also one kept across a sign-in', async () => {
    window.sessionStorage.setItem('autogenbook.join-token', 'tok-gone');
    renderRouterApp('/join');
    expect(
      await screen.findByRole('heading', { name: 'This link no longer works' }),
    ).toBeInTheDocument();
    expect(window.sessionStorage.length).toBe(0);
  });

  it('does not call a link dead when the sign-in limit refused the look-up', async () => {
    db.links.set('tok-busy', { kind: 'password', email: 'maria@example.org', userId: 'u-9' });
    let refused = true;
    server.use(
      http.post('*/api/v1/join/lookup', () =>
        refused
          ? new Response('{"title":"Too many attempts","status":429}', {
              status: 429,
              headers: { 'X-Rate-Limited': '1', 'Retry-After': '60' },
            })
          : undefined,
      ),
    );
    const user = userEvent.setup();
    openLink('tok-busy');
    expect(await screen.findByRole('alert')).toHaveTextContent('Too many attempts');
    expect(
      screen.queryByRole('heading', { name: 'This link no longer works' }),
    ).not.toBeInTheDocument();
    refused = false;
    await user.click(screen.getByRole('button', { name: 'Try again' }));
    expect(await screen.findByRole('heading', { name: 'Set your password' })).toBeInTheDocument();
  });

  it('shows the dead-link card when the link died between look-up and submit', async () => {
    db.links.set('tok-race', { kind: 'password', email: 'maria@example.org', userId: 'u-9' });
    signedOut();
    const user = userEvent.setup();
    openLink('tok-race');
    await user.type(await screen.findByLabelText('Password'), 'a long enough password');
    db.links.delete('tok-race');
    await user.click(screen.getByRole('button', { name: 'Set password' }));
    expect(
      await screen.findByRole('heading', { name: 'This link no longer works' }),
    ).toBeInTheDocument();
  });

  it('asks to sign in again when the session ended before joining', async () => {
    db.links.set('tok-mine', {
      kind: 'invite',
      email: 'researcher@autogenbook.dev',
      projectId: PROJECT,
      role: 'reader',
    });
    const user = userEvent.setup();
    openLink('tok-mine');
    await screen.findByRole('button', { name: 'Join' });
    signedOut();
    server.use(
      http.post('*/api/v1/join', () =>
        problemResponse(409, 'Conflict', '/api/v1/join', 'sign in first', 'sign_in_required'),
      ),
    );
    await user.click(screen.getByRole('button', { name: 'Join' }));
    expect(await screen.findByRole('button', { name: 'Sign in' })).toBeInTheDocument();
  });

  it('signed in as someone else: signs out and comes back to the link', async () => {
    const grace = MOCK_ACCOUNTS[0]!;
    db.links.set('tok-grace', {
      kind: 'invite',
      email: grace.email,
      projectId: PROJECT,
      role: 'editor',
    });
    const user = userEvent.setup();
    openLink('tok-grace');
    expect(await screen.findByText(/you are signed in as/)).toBeInTheDocument();
    const navigate = vi.spyOn(appRouter, 'navigate').mockResolvedValue(undefined);
    await user.click(screen.getByRole('button', { name: 'Sign out' }));
    await waitFor(() =>
      expect(navigate).toHaveBeenCalledWith({ to: '/login', search: { redirect: '/join' } }),
    );
    expect(window.sessionStorage.getItem('autogenbook.join-token')).toBe('tok-grace');
    navigate.mockRestore();
  });
});
