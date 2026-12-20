import { act, screen, within } from '@testing-library/react';
import { EditorView } from '@codemirror/view';
import userEvent from '@testing-library/user-event';
import { vi } from 'vitest';
import { describe, expect, it } from 'vitest';

import { renderRouterApp } from '@/test/router-test-utils';

// `ManuscriptSheet` is a lazily-loaded chunk (see manuscript-sheet-preview.route.test.tsx).
const LONG = { timeout: 10000 };
const ROUTE = '/p/book-consensus-quantum-2026?node=sec-1-1';

describe('Studio editor header and status bar (routed, MSW-backed)', () => {
  it('renders the lock, Write/Source, Chapter options and the Copilot button', async () => {
    renderRouterApp(ROUTE);

    expect(await screen.findByRole('button', { name: 'Lock content' }, LONG)).toBeEnabled();
    expect(screen.getByRole('radio', { name: 'Write', checked: true })).toBeInTheDocument();
    expect(screen.getByRole('radio', { name: 'Source', checked: false })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Chapter options' })).toBeEnabled();
    expect(screen.getByRole('button', { name: 'Copilot' })).not.toHaveAttribute('aria-disabled');
    expect(screen.getByRole('button', { name: 'Proofread' })).not.toHaveAttribute('aria-disabled');
  }, 15000);

  it('proofreads the section from the header: a proofread card appears in the margin', async () => {
    const user = userEvent.setup();
    renderRouterApp(ROUTE);

    await user.click(await screen.findByRole('button', { name: 'Proofread' }, LONG));
    const progress = await screen.findByRole('list', { name: 'Progress' }, LONG);
    expect(within(progress).getByText(/Proofread/)).toBeInTheDocument();
  }, 15000);

  it('opens Chapter options as a popover from the header chip', async () => {
    const user = userEvent.setup();
    renderRouterApp(ROUTE);

    await user.click(await screen.findByRole('button', { name: 'Chapter options' }, LONG));
    const popover = await screen.findByRole('dialog', { name: 'Chapter options' });
    // The brief is the first field and takes the cursor; the writer instructions follow.
    expect(within(popover).getByRole('textbox', { name: 'Brief' })).toHaveFocus();
    expect(
      within(popover).getByRole('textbox', { name: 'Writer instructions' }),
    ).toBeInTheDocument();
    expect(await within(popover).findByRole('radiogroup', { name: 'Source scope' })).toBeVisible();
  }, 15000);

  it('opens the sources drawer from the status bar and Change scope leads to Chapter options', async () => {
    const user = userEvent.setup();
    renderRouterApp(ROUTE);

    await user.click(await screen.findByRole('button', { name: /^\d+ sources?$/ }, LONG));
    const drawer = await screen.findByRole('region', { name: 'Sources for this section' });
    expect(await within(drawer).findByRole('list', { name: 'Effective sources' })).toBeVisible();

    // Escape inside the drawer closes it and hands focus back to the status bar button.
    within(drawer).getByRole('button', { name: 'Change scope' }).focus();
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('region', { name: 'Sources for this section' })).toBeNull();
    expect(screen.getByRole('button', { name: /^\d+ sources?$/ })).toHaveFocus();
    await user.click(screen.getByRole('button', { name: /^\d+ sources?$/ }));
    const drawer2 = await screen.findByRole('region', { name: 'Sources for this section' });

    await user.click(within(drawer2).getByRole('button', { name: 'Change scope' }));
    expect(screen.queryByRole('region', { name: 'Sources for this section' })).toBeNull();
    expect(await screen.findByRole('dialog', { name: 'Chapter options' })).toBeVisible();
  }, 15000);

  it("the outline row's Brief action opens Chapter options on the brief, the cursor after its text", async () => {
    const user = userEvent.setup();
    renderRouterApp('/p/book-consensus-quantum-2026');

    const tree = await screen.findByRole('tree', { name: 'Outline' }, LONG);
    const row = within(tree)
      .getByText('Formal Safety and Liveness Definitions')
      .closest<HTMLElement>('[role="treeitem"]')!;
    // Nothing under the row: the brief is not edited in the outline.
    expect(within(tree).queryByRole('textbox')).toBeNull();
    await user.click(within(row).getByRole('button', { name: 'Brief' }));

    const popover = await screen.findByRole('dialog', { name: 'Chapter options' }, LONG);
    const brief = within(popover).getByRole<HTMLTextAreaElement>('textbox', { name: 'Brief' });
    await vi.waitFor(() => expect(brief).toHaveFocus());
    expect(brief.selectionStart).toBe(brief.value.length);
    expect(row).toHaveAttribute('aria-selected', 'true');
  }, 15000);

  it("the context menu's Edit brief opens Chapter options on the brief and it stays open", async () => {
    const user = userEvent.setup();
    // The section is already open: the popover opens at once, before the menu hands focus back.
    renderRouterApp(ROUTE);
    await screen.findByRole('button', { name: 'Chapter options' }, LONG);

    const tree = await screen.findByRole('tree', { name: 'Outline' }, LONG);
    const line = within(tree)
      .getByText('Formal Safety and Liveness Definitions')
      .closest<HTMLElement>('[data-row-line]')!;
    await user.pointer({ keys: '[MouseRight]', target: line });
    await user.click(await screen.findByRole('menuitem', { name: /^Edit brief/ }));

    const popover = await screen.findByRole('dialog', { name: 'Chapter options' }, LONG);
    const brief = within(popover).getByRole('textbox', { name: 'Brief' });
    await vi.waitFor(() => expect(brief).toHaveFocus());
    // The menu's close hands focus nowhere: the popover is still open a moment later.
    await new Promise((resolve) => setTimeout(resolve, 100));
    expect(screen.getByRole('dialog', { name: 'Chapter options' })).toBeVisible();
    expect(brief).toHaveFocus();
  }, 15000);

  it('Alt+Enter on a focused outline row opens its brief', async () => {
    const user = userEvent.setup();
    renderRouterApp('/p/book-consensus-quantum-2026');

    const tree = await screen.findByRole('tree', { name: 'Outline' }, LONG);
    const row = within(tree)
      .getByText('Formal Safety and Liveness Definitions')
      .closest<HTMLElement>('[role="treeitem"]')!;
    row.focus();
    await user.keyboard('{Alt>}{Enter}{/Alt}');

    const popover = await screen.findByRole('dialog', { name: 'Chapter options' }, LONG);
    await vi.waitFor(() =>
      expect(within(popover).getByRole('textbox', { name: 'Brief' })).toHaveFocus(),
    );
    // Not a rename: no title field opened.
    expect(within(tree).queryByRole('textbox', { name: 'Title' })).toBeNull();
  }, 15000);

  it('shows the caret in the Source view and moves it without reconfiguring CodeMirror', async () => {
    const user = userEvent.setup();
    renderRouterApp(ROUTE);

    expect(screen.queryByText(/^Ln \d+, Col \d+$/)).not.toBeInTheDocument();
    await user.click(await screen.findByRole('radio', { name: 'Source' }, LONG));
    expect(await screen.findByText(/^Ln \d+, Col \d+$/, {}, LONG)).toBeInTheDocument();

    const view = EditorView.findFromDOM(document.querySelector('.cm-editor') as HTMLElement)!;
    const dispatch = vi.spyOn(view, 'dispatch');
    act(() => view.dispatch({ selection: { anchor: 3 } }));
    act(() => view.dispatch({ selection: { anchor: 5 } }));
    expect(screen.getByText('Ln 1, Col 6')).toBeInTheDocument();
    // Our two dispatches only: a reconfigure would add a third from the CodeMirror wrapper.
    expect(dispatch).toHaveBeenCalledTimes(2);
  }, 20000);

  it('selects Write/Source with the arrow keys (radio pattern)', async () => {
    const user = userEvent.setup();
    renderRouterApp(ROUTE);

    const write = await screen.findByRole('radio', { name: 'Write' }, LONG);
    write.focus();
    await user.keyboard('{ArrowRight}');
    expect(screen.getByRole('radio', { name: 'Source', checked: true })).toHaveFocus();
    await user.keyboard('{ArrowLeft}');
    expect(screen.getByRole('radio', { name: 'Write', checked: true })).toBeInTheDocument();
  }, 15000);

  it('keeps the toolbar a size container whose left group clips instead of overlapping the right', async () => {
    renderRouterApp(ROUTE);
    const write = await screen.findByRole('radio', { name: 'Write' }, LONG);
    const left = write.parentElement!.parentElement!;
    const toolbar = left.parentElement!;
    // jsdom has no layout: assert the structure the CSS relies on (browser-measured separately).
    expect(toolbar).toHaveClass('@container');
    expect(left).toHaveClass('flex-1', 'min-w-0', 'overflow-hidden');
    expect(within(toolbar).getByRole('button', { name: 'More actions' })).toBeInTheDocument();
    expect(within(toolbar).getByRole('status')).toBeInTheDocument();
  }, 15000);
});
