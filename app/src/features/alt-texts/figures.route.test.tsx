import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it } from 'vitest';

import { setAlt } from '@/mocks/alt-texts';
import { db } from '@/mocks/db';
import { useUiStore } from '@/stores/ui-store';
import { renderRouterApp } from '@/test/router-test-utils';

const PROJECT = 'book-consensus-quantum-2026';
const LONG = { timeout: 10000 };
const A = 'fig_lamport_page_3_1';
const B = 'fig_lamport_page_4_1';

function place(): void {
  const node = db.outlineNodes.get('sec-1-1')!;
  db.outlineNodes.set(node.id, {
    ...node,
    contentMarkdown: `Generals must agree. A traitor [fig:${A}] can send different orders. They vote.\n\n![A traitor](fig:${A})\n\n![Loyal lieutenants](fig:${B})\n`,
  });
}

function altOf(key: string) {
  return [...db.figures.values()].find((f) => f.projectId === PROJECT && f.key === key);
}

beforeEach(() => useUiStore.getState().closeModal());

describe('text alternatives of figures (issue #459)', () => {
  it('goes through the figures from the keyboard, confirms one and drafts the rest', async () => {
    place();
    const user = userEvent.setup();
    renderRouterApp(`/p/${PROJECT}`);
    await screen.findByRole('tree', { name: 'Outline' }, LONG);
    await user.click(screen.getByRole('button', { name: 'Export' }));
    await user.click(await screen.findByRole('button', { name: 'Figures: 2 unconfirmed' }, LONG));
    const dialog = await screen.findByRole('dialog', { name: 'Figures' }, LONG);
    const list = within(dialog).getByRole('listbox', { name: 'Figures' });
    await waitFor(() => expect(within(list).getAllByRole('option')).toHaveLength(2));
    expect(within(list).getAllByRole('option')[0]).toHaveAttribute('aria-selected', 'true');
    // The sentence of the book that refers to the picture, the reference drawn as an icon.
    expect(within(dialog).getByRole('blockquote')).toHaveTextContent(
      'A traitor () can send different orders.',
    );
    expect(within(dialog).getByRole('img', { name: 'this figure' })).toBeInTheDocument();

    const box = within(dialog).getByRole('textbox', { name: 'Text alternative' });
    await user.type(box, 'Two generals send opposite orders.');
    await user.keyboard('{Enter}');
    await waitFor(() => expect(altOf(A)?.altState).toBe('confirmed'));
    expect(altOf(A)?.altText).toBe('Two generals send opposite orders.');
    // Confirming moves on to the next figure.
    await waitFor(() =>
      expect(within(list).getAllByRole('option')[1]).toHaveAttribute('aria-selected', 'true'),
    );
    expect(within(list).getAllByRole('option')[0]).toContainElement(
      within(list).getByRole('img', { name: 'Confirmed' }),
    );

    await user.click(within(dialog).getByRole('button', { name: 'Draft the unconfirmed ones' }));
    expect(
      await within(dialog).findByDisplayValue(`Three boxes in a row for ${B}.`, {}, LONG),
    ).toBeInTheDocument();
    expect(altOf(A)?.altText).toBe('Two generals send opposite orders.'); // the confirmed one stays
    expect(within(list).getByRole('img', { name: 'Drafted, not confirmed' })).toBeInTheDocument();

    // From the list: Enter confirms the draft as it stands; ↑ goes back; E edits.
    list.focus();
    await user.keyboard('{Enter}');
    await waitFor(() => expect(altOf(B)?.altState).toBe('confirmed'));
    await user.keyboard('{ArrowUp}');
    expect(within(list).getAllByRole('option')[0]).toHaveAttribute('aria-selected', 'true');
    expect(within(dialog).getByRole('textbox', { name: 'Text alternative' })).toHaveValue(
      'Two generals send opposite orders.',
    );
    await user.keyboard('e');
    expect(within(dialog).getByRole('textbox', { name: 'Text alternative' })).toHaveFocus();
  }, 30000);

  it('shows a reader the figures and their text alternatives without anything that changes them', async () => {
    place();
    setAlt(PROJECT, A, 'A draft nobody checked.', 'drafted', true);
    setAlt(PROJECT, B, 'Loyal lieutenants in a row.', 'confirmed', true);
    db.setRole(PROJECT, 'reader');
    const user = userEvent.setup();
    renderRouterApp(`/p/${PROJECT}`);
    await user.click(await screen.findByRole('button', { name: 'Export' }, LONG));
    await user.click(await screen.findByRole('button', { name: 'Figures: 1 unconfirmed' }, LONG));
    const dialog = await screen.findByRole('dialog', { name: 'Figures' }, LONG);
    await within(dialog).findAllByRole('option', {}, LONG);
    expect(within(dialog).getByRole('textbox', { name: 'Text alternative' })).toHaveAttribute(
      'readonly',
    );
    // A reader gets what an export prints: no unchecked draft, the confirmed text.
    expect(within(dialog).getByRole('textbox', { name: 'Text alternative' })).toHaveValue('');
    await user.click(within(dialog).getAllByRole('option')[1]!);
    expect(within(dialog).getByRole('textbox', { name: 'Text alternative' })).toHaveValue(
      'Loyal lieutenants in a row.',
    );
    for (const name of ['Confirm', 'Draft', 'Draft the unconfirmed ones']) {
      expect(within(dialog).queryByRole('button', { name })).not.toBeInTheDocument();
    }
  }, 30000);

  it('warns in the export dialog of the sections whose figures go out with their caption; Review opens the first (issue #480)', async () => {
    place();
    setAlt(PROJECT, A, 'Two generals send opposite orders.', 'confirmed', false);
    const user = userEvent.setup();
    renderRouterApp(`/p/${PROJECT}`);
    await screen.findByRole('tree', { name: 'Outline' }, LONG);
    await user.click(screen.getByRole('button', { name: 'Export' }));
    const exportDialog = await screen.findByRole('dialog', { name: 'Export' }, LONG);
    const warning = await within(exportDialog).findByTestId('alt-text-warning', {}, LONG);
    await waitFor(() =>
      expect(warning).toHaveTextContent(
        'Alt text not confirmed in section 1.1 “Formal Safety and Liveness Definitions” (1 figure). This figure is exported with its caption as the alternative text.',
      ),
    );
    // Announced: a status region there from the dialog's start, filled once the warning shows.
    const announcement = within(exportDialog).getByTestId('alt-text-announcement');
    expect(announcement).toHaveAttribute('role', 'status');
    await waitFor(() =>
      expect(announcement).toHaveTextContent(/^Alt text not confirmed in section 1\.1 “Formal/),
    );

    await user.click(within(warning).getByRole('button', { name: 'Review' }));
    const dialog = await screen.findByRole('dialog', { name: 'Figures' }, LONG);
    const list = within(dialog).getByRole('listbox', { name: 'Figures' });
    // On the unconfirmed figure, not the first one.
    await waitFor(() =>
      expect(within(list).getAllByRole('option')[1]).toHaveAttribute('aria-selected', 'true'),
    );
    await user.type(
      within(dialog).getByRole('textbox', { name: 'Text alternative' }),
      'Loyal lieutenants in a row.',
    );
    await user.keyboard('{Enter}');
    await waitFor(() => expect(altOf(B)?.altState).toBe('confirmed'));
    await user.keyboard('{Escape}');
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());

    await user.click(screen.getByRole('button', { name: 'Export' }));
    const again = await screen.findByRole('dialog', { name: 'Export' }, LONG);
    await within(again).findByRole('button', { name: 'Figures: all confirmed' }, LONG);
    expect(within(again).queryByTestId('alt-text-warning')).not.toBeInTheDocument();
    expect(within(again).getByTestId('alt-text-announcement')).toBeEmptyDOMElement();
  }, 30000);

  it('shows a reader the warning without Review (issue #480)', async () => {
    place();
    setAlt(PROJECT, A, 'A draft nobody checked.', 'drafted', true);
    db.setRole(PROJECT, 'reader');
    const user = userEvent.setup();
    renderRouterApp(`/p/${PROJECT}`);
    await user.click(await screen.findByRole('button', { name: 'Export' }, LONG));
    const exportDialog = await screen.findByRole('dialog', { name: 'Export' }, LONG);
    const warning = await within(exportDialog).findByTestId('alt-text-warning', {}, LONG);
    await waitFor(() => expect(warning).toHaveTextContent('section 1.1 “Formal Safety'));
    expect(warning).toHaveTextContent('(2 figures)');
    expect(within(warning).queryByRole('button')).not.toBeInTheDocument();
  }, 30000);

  it('keeps the dialog open on Escape in the text and a failed save on its own figure', async () => {
    place();
    const user = userEvent.setup();
    renderRouterApp(`/p/${PROJECT}`);
    await screen.findByRole('tree', { name: 'Outline' }, LONG);
    await user.click(screen.getByRole('button', { name: 'Export' }));
    await user.click(await screen.findByRole('button', { name: 'Figures: 2 unconfirmed' }, LONG));
    const dialog = await screen.findByRole('dialog', { name: 'Figures' }, LONG);
    const list = within(dialog).getByRole('listbox', { name: 'Figures' });
    await waitFor(() => expect(list).toHaveFocus());

    // E edits; Escape drops the edit and goes back to the list, the dialog stays.
    await user.keyboard('e');
    const box = within(dialog).getByRole('textbox', { name: 'Text alternative' });
    expect(box).toHaveFocus();
    await user.type(box, 'Not this.');
    await user.keyboard('{Escape}');
    expect(screen.getByRole('dialog', { name: 'Figures' })).toBeInTheDocument();
    expect(list).toHaveFocus();
    expect(box).toHaveValue('');

    // A save that fails keeps the text, and its error, on its own figure.
    db.altSaveFailure = 500;
    await user.keyboard('e');
    await user.type(box, 'Two generals.');
    await user.keyboard('{Enter}');
    await waitFor(() =>
      expect(within(list).getAllByRole('option')[1]).toHaveAttribute('aria-selected', 'true'),
    );
    expect(await screen.findByText(/try again/, {}, LONG)).toBeInTheDocument(); // the toast
    await user.keyboard('{ArrowUp}');
    expect(within(dialog).getByRole('textbox', { name: 'Text alternative' })).toHaveValue(
      'Two generals.',
    );
    expect(within(dialog).getByRole('alert')).toHaveTextContent(/try again/);
    expect(altOf(A)?.altText ?? null).toBeNull();
    // Dropped, so closing the dialog at the end of the test saves nothing into the next one.
    await user.click(within(dialog).getByRole('textbox', { name: 'Text alternative' }));
    await user.keyboard('{Escape}');
  }, 30000);

  it('shows a draft that arrives on a figure typed back to its text, and keeps one still typed', async () => {
    place();
    const user = userEvent.setup();
    renderRouterApp(`/p/${PROJECT}`);
    await screen.findByRole('tree', { name: 'Outline' }, LONG);
    await user.click(screen.getByRole('button', { name: 'Export' }));
    await user.click(await screen.findByRole('button', { name: 'Figures: 2 unconfirmed' }, LONG));
    const dialog = await screen.findByRole('dialog', { name: 'Figures' }, LONG);
    const list = within(dialog).getByRole('listbox', { name: 'Figures' });
    await waitFor(() => expect(list).toHaveFocus());
    const box = within(dialog).getByRole('textbox', { name: 'Text alternative' });
    // A: typed and typed back - no edit. B: typed and left typed (saved and confirmed on leaving).
    await user.keyboard('e');
    await user.type(box, 'x{Backspace}');
    await user.keyboard('{Alt>}{ArrowDown}{/Alt}');
    await user.type(box, 'Lieutenants.');
    await user.keyboard('{Alt>}{ArrowUp}{/Alt}');
    await waitFor(() => expect(altOf(B)?.altText).toBe('Lieutenants.'));
    expect(altOf(A)?.altText ?? null).toBeNull(); // nothing was saved for the edit typed back
    await user.click(within(dialog).getByRole('button', { name: 'Draft the unconfirmed ones' }));
    // A adopts its draft; B, confirmed, was not drafted again.
    expect(
      await within(dialog).findByDisplayValue(`Three boxes in a row for ${A}.`, {}, LONG),
    ).toBeInTheDocument();
    expect(altOf(B)?.altText).toBe('Lieutenants.');
  }, 30000);
});
