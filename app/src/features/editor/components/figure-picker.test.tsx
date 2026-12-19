import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';

import { db } from '@/mocks/db';
import { FIGURES_PROJECT_ID } from '@/mocks/fixtures';
import { FiguresContext } from '@/features/editor/lib/figure-context';
import { figureWords } from '@/features/editor/lib/figures';
import { renderWithProviders } from '@/test/component-test-utils';

import { FigurePicker } from './figure-picker';

function renderPicker(overrides: Partial<React.ComponentProps<typeof FigurePicker>> = {}) {
  const props = {
    projectId: FIGURES_PROJECT_ID,
    preferredSourceIds: new Set<string>(),
    disabledReason: null,
    onPlace: vi.fn(),
    onReference: vi.fn(),
    ...overrides,
  };
  renderWithProviders(<FigurePicker {...props} />);
  return props;
}

describe('FigurePicker', () => {
  it("lists the project's kept figures and places one", async () => {
    const user = userEvent.setup();
    const props = renderPicker();
    await user.click(screen.getByRole('button', { name: 'Figures' }));

    const list = await screen.findByRole('list', { name: 'Figures' });
    expect(within(list).getAllByRole('listitem')).toHaveLength(2);
    await user.click(
      within(list).getByRole('button', { name: 'Place The commander is a traitor' }),
    );
    expect(props.onPlace).toHaveBeenCalledWith(
      expect.objectContaining({ key: 'fig_lamport_page_4_1' }),
    );
    expect(screen.queryByRole('list', { name: 'Figures' })).not.toBeInTheDocument();
  });

  it('refers to a figure from its link button', async () => {
    const user = userEvent.setup();
    const props = renderPicker();
    await user.click(screen.getByRole('button', { name: 'Figures' }));
    await user.click(
      await screen.findByRole('button', { name: 'Refer to Lieutenant 3 is a traitor' }),
    );
    expect(props.onReference).toHaveBeenCalledWith(
      expect.objectContaining({ key: 'fig_lamport_page_3_1' }),
    );
    expect(props.onPlace).not.toHaveBeenCalled();
  });

  it("searches, and lists the section's own sources first", async () => {
    // A figure of a source the API lists after the Lamport paper.
    db.figures.set('other', {
      ...db.figures.get('figure-lamport-2')!,
      id: 'other',
      key: 'fig_other_page_1_1',
      sourceId: 'file-castro-liskov-pbft-source',
      caption: 'Commander protocol phases',
    });
    const user = userEvent.setup();
    renderPicker({ preferredSourceIds: new Set(['file-castro-liskov-pbft-source']) });
    await user.click(screen.getByRole('button', { name: 'Figures' }));

    const list = await screen.findByRole('list', { name: 'Figures' });
    await waitFor(() => expect(within(list).getAllByRole('listitem')).toHaveLength(3));
    expect(within(list).getAllByRole('listitem')[0]).toHaveTextContent('Commander protocol phases');

    await user.type(screen.getByRole('textbox', { name: 'Search figures' }), 'protocol phases');
    await waitFor(() => expect(within(list).getAllByRole('listitem')).toHaveLength(1));
  });

  it('shows the number of a figure already placed in the book, and refers to it', async () => {
    const user = userEvent.setup();
    const onPlace = vi.fn();
    const onReference = vi.fn();
    renderWithProviders(
      <FiguresContext.Provider
        value={{
          projectId: FIGURES_PROJECT_ID,
          words: figureWords('cs'),
          numbers: new Map([['fig_lamport_page_3_1', '2.1']]),
          nodeId: 'n1',
          placedIn: new Map([['fig_lamport_page_3_1', 'n1']]),
          figures: new Map(),
          sources: new Map(),
          loading: false,
        }}
      >
        <FigurePicker
          projectId={FIGURES_PROJECT_ID}
          preferredSourceIds={new Set()}
          disabledReason={null}
          onPlace={onPlace}
          onReference={onReference}
        />
      </FiguresContext.Provider>,
    );
    await user.click(screen.getByRole('button', { name: 'Figures' }));
    // Printed once: a placed figure is only referred to, from the tile itself.
    const placed = await screen.findByRole('button', {
      name: 'Refer to Lieutenant 3 is a traitor',
    });
    expect(placed).toHaveAccessibleDescription('Obrázek 2.1');
    expect(within(placed).getByText('2.1')).toBeInTheDocument();
    expect(
      screen.getAllByRole('button', { name: 'Refer to Lieutenant 3 is a traitor' }),
    ).toHaveLength(1);
    expect(
      screen.getByRole('button', { name: 'Place The commander is a traitor' }),
    ).not.toHaveAccessibleDescription(/Obrázek/);
    await user.click(placed);
    expect(onReference).toHaveBeenCalledWith(
      expect.objectContaining({ key: 'fig_lamport_page_3_1' }),
    );
    expect(onPlace).not.toHaveBeenCalled();
  });

  it('says why it cannot be used', () => {
    renderPicker({ disabledReason: 'Not here' });
    expect(screen.getByRole('button', { name: 'Figures' })).toHaveAttribute(
      'aria-disabled',
      'true',
    );
  });
});
