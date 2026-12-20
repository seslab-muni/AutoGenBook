import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it } from 'vitest';

import { db } from '@/mocks/db';
import { FIGURES_PROJECT_ID, FIGURES_SOURCE_ID } from '@/mocks/fixtures';
import { useUiStore } from '@/stores/ui-store';
import { renderWithProviders } from '@/test/component-test-utils';

import { SourcesDialog } from './sources-dialog';

afterEach(() => {
  useUiStore.setState({ activeModal: null });
});

/** Opens the sources dialog and, from the Lamport row's figure count, its gallery. */
async function openGallery() {
  const user = userEvent.setup();
  useUiStore.setState({ activeModal: 'sources' });
  renderWithProviders(<SourcesDialog projectId={FIGURES_PROJECT_ID} />);
  // Two kept figures; the one the user set aside and the one the miner did are not counted.
  await user.click(await screen.findByRole('button', { name: '2 figures' }));
  const gallery = await screen.findByRole('dialog', {
    name: 'Lamport_1982_ByzantineGenerals.pdf',
  });
  await within(gallery).findByRole('button', { name: 'Open Lieutenant 3 is a traitor' });
  return { user, gallery };
}

function figure(id: string) {
  return db.figures.get(id)!;
}

describe('FigureGallery', () => {
  it('shows kept and user-excluded figures, the miner-excluded ones folded away', async () => {
    const { user, gallery } = await openGallery();

    const tiles = within(gallery).getAllByRole('listitem');
    expect(tiles).toHaveLength(3);
    const excluded = tiles.find((tile) => tile.hasAttribute('data-excluded'))!;
    expect(within(excluded).getByRole('button', { name: 'Include' })).toBeInTheDocument();

    const fold = within(gallery).getByRole('button', { name: 'Set aside automatically: 1' });
    expect(fold).toHaveAttribute('aria-expanded', 'false');
    await user.click(fold);
    expect(within(gallery).getAllByRole('listitem')).toHaveLength(4);
  });

  it('marks a table picture printed as a rebuilt table, and shows its cells in the single view', async () => {
    db.figures.set('figure-lamport-1', {
      ...figure('figure-lamport-1'),
      kind: 'table',
      table: [
        ['General', 'Order'],
        ['Lieutenant 3', 'Retreat'],
      ],
    });
    const { user, gallery } = await openGallery();
    const tile = within(gallery)
      .getByRole('button', { name: 'Open Lieutenant 3 is a traitor' })
      .closest('li')!;
    expect(within(tile).getByRole('img', { name: 'Printed as a table' })).toBeInTheDocument();
    await user.click(within(tile).getByRole('button', { name: 'Open Lieutenant 3 is a traitor' }));
    expect(await within(gallery).findByRole('cell', { name: 'Retreat' })).toBeInTheDocument();
  });

  it('excludes and includes a figure', async () => {
    const { user, gallery } = await openGallery();
    const tile = within(gallery)
      .getByRole('button', { name: 'Open Lieutenant 3 is a traitor' })
      .closest('li')!;

    await user.click(within(tile).getByRole('button', { name: 'Exclude' }));
    await waitFor(() => expect(figure('figure-lamport-1').excluded).toBe(true));
    expect(figure('figure-lamport-1').excludeReason).toBe('user');
    await waitFor(() => expect(tile).toHaveAttribute('data-excluded'));

    await user.click(within(tile).getByRole('button', { name: 'Include' }));
    await waitFor(() => expect(figure('figure-lamport-1').excluded).toBe(false));
  });

  it('saves a caption edited in place', async () => {
    const { user, gallery } = await openGallery();
    const tile = within(gallery)
      .getByRole('button', { name: 'Open The commander is a traitor' })
      .closest('li')!;
    const caption = within(tile).getByRole('textbox', { name: 'Caption' });

    await user.clear(caption);
    await user.type(caption, 'Zrádný velitel');
    await user.tab();
    await waitFor(() => expect(figure('figure-lamport-2').caption).toBe('Zrádný velitel'));
  });

  it('opens a figure large and moves through them with the arrow keys', async () => {
    const { user, gallery } = await openGallery();
    await user.click(
      within(gallery).getByRole('button', { name: 'Open Lieutenant 3 is a traitor' }),
    );

    expect(within(gallery).getByText('1/3')).toBeInTheDocument();
    const large = within(gallery).getByRole('img', { name: 'Lieutenant 3 is a traitor' });
    expect(large.getAttribute('src')).toContain('size=full');

    fireEvent.keyDown(within(gallery).getByRole('group'), { key: 'ArrowRight' });
    expect(within(gallery).getByText('2/3')).toBeInTheDocument();
    expect(within(gallery).getByRole('img', { name: 'The commander is a traitor' })).toBeVisible();
    expect(within(gallery).getByRole('button', { name: 'Previous figure' })).toBeEnabled();

    await user.keyboard('{Escape}');
    expect(within(gallery).getAllByRole('listitem')).toHaveLength(3);
    // Back on the tile of the figure that was shown.
    await waitFor(() =>
      expect(
        within(gallery).getByRole('button', { name: 'Open The commander is a traitor' }),
      ).toHaveFocus(),
    );
  });

  it('marks the source as own work', async () => {
    const { user, gallery } = await openGallery();
    const toggle = within(gallery).getByRole('button', { name: 'Own work' });
    expect(toggle).toHaveAttribute('aria-pressed', 'false');

    await user.click(toggle);
    await waitFor(() => expect(db.sources.get(FIGURES_SOURCE_ID)?.ownWork).toBe(true));
    await waitFor(() => expect(toggle).toHaveAttribute('aria-pressed', 'true'));
  });
});
