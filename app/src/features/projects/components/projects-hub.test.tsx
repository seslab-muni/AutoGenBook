import userEvent from '@testing-library/user-event';
import { screen, within } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';

import { usePaletteStore } from '@/features/commands/palette-store';
import { useUiStore } from '@/stores/ui-store';
import { renderRouterApp } from '@/test/router-test-utils';

afterEach(() => {
  useUiStore.setState({ activeModal: null });
  usePaletteStore.getState().closePalette();
});

describe('ProjectsHub', () => {
  it("lists the seeded projects, with one search: the header's", async () => {
    renderRouterApp('/');

    expect(
      await screen.findByRole('heading', { name: /Distributed Consensus & Quantum Fault/i }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole('heading', { name: /Deep Reinforcement Learning & Multi-Agent Planning/i }),
    ).toBeInTheDocument();
    expect(screen.getByText(/3 projects/i)).toBeInTheDocument();
    // Issue #427: no filter of its own under the header's search field.
    expect(screen.queryByRole('textbox')).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Search' })).toBeInTheDocument();
  });

  it('finds a project from the header by an author, lists it there and opens it', async () => {
    const user = userEvent.setup();
    renderRouterApp('/');

    await screen.findByRole('heading', { name: /Distributed Consensus & Quantum Fault/i });
    await user.click(screen.getByRole('button', { name: 'Search' }));
    const palette = await screen.findByRole('dialog', { name: 'Search' }, { timeout: 10000 });
    // An author of the quantum book only, in lower case: not in any title.
    await user.keyboard('rostova');
    // Its owner is the row's second line, and part of its name.
    const row = await within(palette).findByRole('option', {
      name: /^Distributed Consensus & Quantum Fault Tolerance.*, Ada Researcher$/,
    });
    expect(within(row).getByText('Ada Researcher')).toBeInTheDocument();
    expect(within(palette).queryByRole('option', { name: /Reinforcement/ })).toBeNull();
    // The cards stay as they were: the palette lists, it does not narrow the hub.
    expect(screen.getByText(/3 projects/i)).toBeInTheDocument();

    await user.click(row);
    expect(
      await screen.findByRole('heading', {
        name: /Distributed Consensus & Quantum Fault Tolerance/i,
        level: 1,
      }),
    ).toBeInTheDocument();
  }, 20000);

  it('opens the new-project modal from the hub header', async () => {
    const user = userEvent.setup();
    renderRouterApp('/');

    await screen.findByRole('heading', { name: /Distributed Consensus & Quantum Fault/i });
    await user.click(screen.getByRole('button', { name: /new project/i }));

    expect(useUiStore.getState().activeModal).toBe('new-project');
    expect(await screen.findByRole('dialog', { name: /new project/i })).toBeInTheDocument();
  });

  it('has the account menu, as the studio does: account settings and sign out', async () => {
    const user = userEvent.setup();
    renderRouterApp('/');

    await screen.findByRole('heading', { name: /Distributed Consensus & Quantum Fault/i });
    await user.click(screen.getByRole('button', { name: 'Account menu' }));
    expect(screen.getByRole('menuitem', { name: /sign out/i })).toBeInTheDocument();
    await user.click(screen.getByRole('menuitem', { name: 'Account settings' }));

    expect(useUiStore.getState().activeModal).toBe('account');
    expect(await screen.findByRole('dialog', { name: /account/i })).toBeInTheDocument();
  });

  it('opens a project when its card is clicked', async () => {
    const user = userEvent.setup();
    renderRouterApp('/');

    await screen.findByRole('heading', { name: /Distributed Consensus & Quantum Fault/i });
    // The card's click target is a full-card overlay button (see `project-card.tsx`), not the
    // heading itself - real browsers hit-test to it regardless of where on the card you click,
    // but jsdom's `user.click` dispatches directly on its target and bubbles through actual DOM
    // ancestors, so the test has to target that button explicitly rather than the heading text.
    await user.click(
      screen.getByRole('button', { name: /Open Distributed Consensus & Quantum Fault/i }),
    );

    expect(
      await screen.findByRole('heading', {
        name: /Distributed Consensus & Quantum Fault Tolerance/i,
        level: 1,
      }),
    ).toBeInTheDocument();
  });
});
