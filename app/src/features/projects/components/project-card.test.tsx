import userEvent from '@testing-library/user-event';
import { screen, within } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';

import { MOCK_USER } from '@/mocks/fixtures';
import { server } from '@/mocks/server';
import { renderRouterApp } from '@/test/router-test-utils';

afterEach(() => {
  server.events.removeAllListeners();
});

describe('ProjectCard actions', () => {
  it("shows the last run's status from the project list, without fetching each run (#327)", async () => {
    const runRequests: string[] = [];
    server.events.on('request:start', ({ request }) => {
      const { pathname } = new URL(request.url);
      if (pathname.startsWith('/api/v1/runs/')) runRequests.push(pathname);
    });
    renderRouterApp('/');

    const card = (
      await screen.findByRole('heading', { name: /Distributed Consensus & Quantum Fault/i })
    ).closest('[data-slot="card"]') as HTMLElement;
    expect(within(card).getByTitle('Last run')).toHaveTextContent(/Succeeded/);
    expect(runRequests).toEqual([]);
  });

  it("shows the last run's cost for a project that has completed one", async () => {
    renderRouterApp('/');

    const card = (
      await screen.findByRole('heading', { name: /Distributed Consensus & Quantum Fault/i })
    ).closest('[data-slot="card"]') as HTMLElement;
    // Seeded in `mocks/fixtures.ts`'s `seedProject` for a project with `hasCompletedRun: true`.
    expect(await within(card).findByText('$6.42')).toBeInTheDocument();
  });

  it('shows the owner name for a project owned by the current user', async () => {
    renderRouterApp('/');

    const card = (
      await screen.findByRole('heading', { name: /Distributed Consensus & Quantum Fault/i })
    ).closest('[data-slot="card"]') as HTMLElement;
    expect(within(card).getByText(MOCK_USER.displayName)).toBeInTheDocument();
  });

  it('shows "—" for a legacy project with no owner', async () => {
    renderRouterApp('/');

    const card = (
      await screen.findByRole('heading', { name: /Deep Reinforcement Learning & Multi-Agent/i })
    ).closest('[data-slot="card"]') as HTMLElement;
    // Seeded as `owned: false` in `mocks/fixtures.ts`.
    expect(within(card).getByText('—')).toBeInTheDocument();
  });

  it('shows no cost for a project with no completed run', async () => {
    renderRouterApp('/');

    const card = (
      await screen.findByRole('heading', { name: /Deep Reinforcement Learning & Multi-Agent/i })
    ).closest('[data-slot="card"]') as HTMLElement;
    expect(within(card).queryByText(/^\$/)).not.toBeInTheDocument();
  });

  it('duplicates a project and navigates to the copy', async () => {
    const user = userEvent.setup();
    renderRouterApp('/');

    const card = (
      await screen.findByRole('heading', { name: /Distributed Consensus & Quantum Fault/i })
    ).closest('[data-slot="card"]') as HTMLElement;
    await user.click(within(card).getByRole('button', { name: /project actions/i }));
    await user.click(await screen.findByRole('menuitem', { name: /duplicate/i }));

    expect(
      await screen.findByRole('heading', {
        name: /Distributed Consensus & Quantum Fault Tolerance \(Copy\)/i,
        level: 1,
      }),
    ).toBeInTheDocument();
  });

  it('deletes a project after confirmation', async () => {
    const user = userEvent.setup();
    renderRouterApp('/');

    const card = (
      await screen.findByRole('heading', { name: /Deep Reinforcement Learning & Multi-Agent/i })
    ).closest('[data-slot="card"]') as HTMLElement;
    await user.click(within(card).getByRole('button', { name: /project actions/i }));
    await user.click(await screen.findByRole('menuitem', { name: /delete/i }));
    await user.click(await screen.findByRole('button', { name: /delete project/i }));

    expect(
      screen.queryByRole('heading', { name: /Deep Reinforcement Learning & Multi-Agent/i }),
    ).not.toBeInTheDocument();
    expect(
      await screen.findByRole('heading', { name: /Distributed Consensus & Quantum Fault/i }),
    ).toBeInTheDocument();
  });
});
