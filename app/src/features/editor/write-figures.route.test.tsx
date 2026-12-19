import { screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { db } from '@/mocks/db';
import { useEditorStore } from '@/stores/editor-store';
import { renderRouterApp } from '@/test/router-test-utils';

// One test per file for routed studio tests that mount the manuscript chunk: see
// `manuscript-sheet-readonly.route.test.tsx`.
const LONG = { timeout: 10000 };

beforeEach(() => useEditorStore.setState({ view: 'write' }));
afterEach(() => vi.unstubAllEnvs());

describe('Figures in the editable Write view (routed, issue #187)', () => {
  it('draws a placed figure numbered for its chapter and places another from the picker', async () => {
    vi.stubEnv('VITE_WRITE_EDITING', '1');
    const node = db.outlineNodes.get('sec-1-1')!;
    db.outlineNodes.set(node.id, {
      ...node,
      contentMarkdown:
        'As [fig:fig_lamport_page_3_1] shows.\n\n![A traitor](fig:fig_lamport_page_3_1)\n\n![Twice](fig:fig_lamport_page_3_1)\n',
    });
    const user = userEvent.setup();
    renderRouterApp('/p/book-consensus-quantum-2026?node=sec-1-1');
    await vi.waitFor(() => expect(document.querySelector('.md-editor')).not.toBeNull(), LONG);

    const [figure, again] = (await screen.findAllByRole('figure', {}, LONG)) as [
      HTMLElement,
      HTMLElement,
    ];
    await vi.waitFor(() => expect(figure).toHaveTextContent('Figure 1.1: A traitor. Source:'));
    // Printed once: the second placement is dropped.
    await vi.waitFor(() =>
      expect(again).toHaveAccessibleName('Placed again, printed as Figure 1.1'),
    );
    expect(screen.getByRole('link', { name: 'Fig.\u00a01.1' })).toBeInTheDocument();
    expect(within(figure).getByRole('button', { name: 'Edit caption' })).toBeInTheDocument();

    await user.click(within(figure).getByRole('button', { name: 'Edit caption' }));
    const form = await screen.findByRole('dialog', { name: 'Figure caption' });
    const input = within(form).getByRole('textbox', { name: 'Caption' });
    await user.clear(input);
    await user.type(input, 'Loyal lieutenants{Enter}');
    await vi.waitFor(() => expect(figure).toHaveTextContent('Figure 1.1: Loyal lieutenants.'));

    await user.click(screen.getByRole('button', { name: 'Figures' }));
    await user.click(
      await screen.findByRole('button', { name: 'Place The commander is a traitor' }, LONG),
    );
    // Placed after the paragraph with the caret (the first one): the figures are renumbered.
    await vi.waitFor(() =>
      expect(screen.getAllByRole('figure').map((item) => item.textContent)).toEqual([
        expect.stringContaining('Figure 1.1: The commander is a traitor.'),
        expect.stringContaining('Figure 1.2: Loyal lieutenants.'),
        'Twice.',
      ]),
    );
    // Saved (autosave, debounced) with the stored contract: placements and references, no numbers.
    await vi.waitFor(
      () =>
        expect(db.outlineNodes.get('sec-1-1')?.contentMarkdown).toBe(
          'As [fig:fig_lamport_page_3_1] shows.\n\n![](fig:fig_lamport_page_4_1)\n\n![Loyal lieutenants](fig:fig_lamport_page_3_1)\n\n![Twice](fig:fig_lamport_page_3_1)\n',
        ),
      LONG,
    );
  }, 30000);
});
