import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { useState } from 'react';
import { describe, expect, it, vi } from 'vitest';

import { db } from '@/mocks/db';
import { renderWithProviders } from '@/test/component-test-utils';

import { getCommands } from '@/features/commands/registry';

import { FILTERED_OUTLINE_MESSAGE } from './outline-row';
import { OutlinePane } from './outline-pane';

// No <Toaster> in component tests: capture toasts (and the delete toast's Undo action) instead.
const toasts = vi.hoisted(() => {
  const toast = Object.assign(vi.fn(), { error: vi.fn(), success: vi.fn() });
  return { toast };
});
vi.mock('sonner', async (importOriginal) => ({
  ...(await importOriginal<typeof import('sonner')>()),
  toast: toasts.toast,
}));

vi.mock('@/api/sse', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/api/sse')>();
  return { ...actual, subscribeRunEvents: vi.fn(() => vi.fn()) };
});

const PROJECT_ID = 'book-consensus-quantum-2026';
const FIRST = 'Foundations of Classical Asynchronous Consensus';
const SECOND = 'Quantum State Sharing & Stabilizer Codes';

function Harness({
  budget = 420,
  onEditBrief = () => {},
}: {
  budget?: number;
  onEditBrief?: (nodeId: string) => void;
}) {
  const [selected, setSelected] = useState<string | null>(null);
  return (
    <OutlinePane
      projectId={PROJECT_ID}
      maxOutlineLevels={3}
      totalPagesBudget={budget}
      equationFrequencyLevel={3}
      selectedNodeId={selected}
      onSelectNode={setSelected}
      onEditBrief={onEditBrief}
    />
  );
}

function nodes() {
  return [...db.outlineNodes.values()].filter((node) => node.projectId === PROJECT_ID);
}

function byTitle(title: string) {
  return nodes().find((node) => node.title === title);
}

async function row(title: string): Promise<HTMLElement> {
  const label = await screen.findByText(title);
  const item = label.closest<HTMLElement>('[role="treeitem"]');
  if (!item) throw new Error(`no row for ${title}`);
  return item;
}

async function line(title: string): Promise<HTMLElement> {
  const label = await screen.findByText(title);
  const item = label.closest<HTMLElement>('[data-row-line]');
  if (!item) throw new Error(`no row for ${title}`);
  return item;
}

async function select(title: string): Promise<HTMLElement> {
  fireEvent.click(await line(title));
  const item = await row(title);
  await waitFor(() => expect(item).toHaveAttribute('aria-selected', 'true'));
  return item;
}

describe('outline tree editor (issue #185)', () => {
  it('renames with Enter, then Enter again names a new sibling saved under the same parent', async () => {
    renderWithProviders(<Harness />);
    const first = await select(FIRST);
    fireEvent.keyDown(first, { key: 'Enter' });
    const input = await screen.findByRole('textbox', { name: 'Title' });
    fireEvent.change(input, { target: { value: 'Foundations' } });
    fireEvent.keyDown(input, { key: 'Enter' });
    await waitFor(() => expect(byTitle('Foundations')).toBeDefined());

    const fresh = await screen.findByRole('textbox', { name: 'Title' });
    expect(fresh).toHaveValue('');
    fireEvent.change(fresh, { target: { value: 'Interlude' } });
    fireEvent.keyDown(fresh, { key: 'Enter' });
    await waitFor(() =>
      expect(byTitle('Interlude')).toMatchObject({ parentId: null, orderIndex: 1 }),
    );

    // An empty new row goes away on Enter: nothing is saved.
    const empty = await screen.findByRole('textbox', { name: 'Title' });
    const count = nodes().length;
    fireEvent.keyDown(empty, { key: 'Enter' });
    await waitFor(() => expect(screen.queryByRole('textbox', { name: 'Title' })).toBeNull());
    expect(nodes()).toHaveLength(count);
  });

  it('Tab while naming a new row indents it under the row above', async () => {
    renderWithProviders(<Harness />);
    const second = await select(SECOND);
    fireEvent.keyDown(second, { key: 'F2' });
    const input = await screen.findByRole('textbox', { name: 'Title' });
    fireEvent.keyDown(input, { key: 'Enter' });
    const fresh = await screen.findByRole('textbox', { name: 'Title' });
    fireEvent.change(fresh, { target: { value: 'Nested' } });
    fireEvent.keyDown(fresh, { key: 'Tab' });
    const indented = await screen.findByRole('textbox', { name: 'Title' });
    expect(indented).toHaveValue('Nested');
    fireEvent.keyDown(indented, { key: 'Enter' });
    await waitFor(() => expect(byTitle('Nested')?.parentId).toBe(byTitle(SECOND)?.id));
  });

  it('Alt+arrows move the selected row; Delete removes it and Ctrl+Z brings it back with its content', async () => {
    renderWithProviders(<Harness />);
    const second = await select(SECOND);
    const id = byTitle(SECOND)?.id;
    // Alt with another modifier is neither a move nor a step.
    fireEvent.keyDown(second, { key: 'ArrowUp', altKey: true, shiftKey: true });
    expect(second).toHaveAttribute('aria-selected', 'true');
    expect(byTitle(SECOND)?.orderIndex).toBe(1);
    fireEvent.keyDown(second, { key: 'ArrowUp', altKey: true });
    await waitFor(() => expect(byTitle(SECOND)?.orderIndex).toBe(0));

    const content = byTitle(SECOND)?.contentMarkdown;
    fireEvent.keyDown(await row(SECOND), { key: 'Delete' });
    await waitFor(() => expect(byTitle(SECOND)).toBeUndefined());
    expect(screen.queryByRole('alertdialog')).toBeNull();

    fireEvent.keyDown(await screen.findByRole('tree'), { key: 'z', ctrlKey: true });
    await waitFor(() => expect(byTitle(SECOND)).toMatchObject({ id, contentMarkdown: content }));
  });

  it('edits the page budget in place and fits the outline to the book budget on request', async () => {
    renderWithProviders(<Harness budget={420} />);
    const first = await line(FIRST);
    const pages = within(first).getByRole('spinbutton', { name: 'Pages' });
    fireEvent.focus(pages);
    fireEvent.change(pages, { target: { value: '12.5' } });
    fireEvent.blur(pages);
    await waitFor(() => expect(byTitle(FIRST)?.targetPages).toBe(12.5));

    const fit = await screen.findByRole('button', { name: 'Fit to budget' });
    await act(async () => {
      fireEvent.click(fit);
    });
    await waitFor(() => {
      const top = nodes().filter((node) => node.parentId === null);
      expect(Math.round(top.reduce((sum, node) => sum + node.targetPages, 0))).toBe(420);
    });
  });

  it("a delete toast's Undo does nothing once a later edit was made", async () => {
    renderWithProviders(<Harness />);
    const second = await select(SECOND);
    fireEvent.keyDown(second, { key: 'Delete' });
    await waitFor(() => expect(byTitle(SECOND)).toBeUndefined());
    const first = await select(FIRST);
    fireEvent.keyDown(first, { key: 'F2' });
    const input = await screen.findByRole('textbox', { name: 'Title' });
    fireEvent.change(input, { target: { value: 'Renamed' } });
    fireEvent.blur(input);
    await waitFor(() => expect(byTitle('Renamed')).toBeDefined());
    const deleted = toasts.toast.mock.calls.find(([title]) => title === SECOND);
    const action = (deleted?.[1] as { action: { onClick: () => void } } | undefined)?.action;
    expect(action).toBeDefined();
    action?.onClick();
    await new Promise((resolve) => setTimeout(resolve, 200));
    expect(byTitle('Renamed')).toBeDefined();
    expect(byTitle(SECOND)).toBeUndefined();
  });

  it('an undo after someone else changed the structure is refused, not applied', async () => {
    renderWithProviders(<Harness />);
    const second = await select(SECOND);
    // Alt with another modifier is neither a move nor a step.
    fireEvent.keyDown(second, { key: 'ArrowUp', altKey: true, shiftKey: true });
    expect(second).toHaveAttribute('aria-selected', 'true');
    expect(byTitle(SECOND)?.orderIndex).toBe(1);
    fireEvent.keyDown(second, { key: 'ArrowUp', altKey: true });
    await waitFor(() => expect(byTitle(SECOND)?.orderIndex).toBe(0));
    db.bumpOutline(PROJECT_ID); // another tab's structural write
    fireEvent.keyDown(await screen.findByRole('tree'), { key: 'z', ctrlKey: true });
    await waitFor(() =>
      expect(toasts.toast.error).toHaveBeenCalledWith(expect.stringMatching(/changed elsewhere/i)),
    );
    expect(byTitle(SECOND)?.orderIndex).toBe(0);
  });

  it('selecting a row shows nothing under it: no new row and no field', async () => {
    renderWithProviders(<Harness />);
    const before = (await screen.findAllByRole('treeitem')).length;
    const first = await select(FIRST);
    expect(screen.getAllByRole('treeitem')).toHaveLength(before);
    expect(within(screen.getByRole('tree')).queryByRole('textbox')).toBeNull();
    // The row line and nothing else: its page budget stays on the line.
    expect(first.children).toHaveLength(1); // the row line, its actions inside it
    expect(within(first).getByRole('spinbutton', { name: 'Pages' })).toBeInTheDocument();
  });

  it('the brief is reached from the row: its Brief action, the context menu and Alt+Enter', async () => {
    const onEditBrief = vi.fn();
    renderWithProviders(<Harness onEditBrief={onEditBrief} />);
    const second = await row(SECOND);
    const id = byTitle(SECOND)?.id;

    fireEvent.click(within(second).getByRole('button', { name: 'Brief' }));
    expect(onEditBrief).toHaveBeenLastCalledWith(id);

    fireEvent.contextMenu(await line(SECOND));
    fireEvent.click(await screen.findByRole('menuitem', { name: /^Edit brief/ }));
    expect(onEditBrief).toHaveBeenCalledTimes(2);

    fireEvent.keyDown(await select(SECOND), { key: 'Enter', altKey: true });
    expect(onEditBrief).toHaveBeenCalledTimes(3);
    expect(screen.queryByRole('textbox', { name: 'Title' })).toBeNull();
  });

  it('the row "+" opens a "New sub-section" field under it; Escape removes it unsaved', async () => {
    renderWithProviders(<Harness />);
    const count = nodes().length;
    const second = await row(SECOND);
    fireEvent.click(within(second).getByRole('button', { name: 'Add sub-section' }));
    const input = await screen.findByRole('textbox', { name: 'Title' });
    expect(input).toHaveAttribute('placeholder', 'New sub-section');
    expect(input).toHaveFocus();
    // Numbered where it lands: the last sub-section of chapter 2.
    const pending = input.closest<HTMLElement>('[data-row-line]');
    const siblings = nodes().filter((node) => node.parentId === byTitle(SECOND)?.id).length;
    expect(pending).toHaveTextContent(`2.${siblings + 1}`);

    fireEvent.keyDown(input, { key: 'Escape' });
    await waitFor(() => expect(screen.queryByRole('textbox', { name: 'Title' })).toBeNull());
    expect(nodes()).toHaveLength(count);
  });

  it('the toolbar "+" opens a "New chapter" field; leaving it empty removes it', async () => {
    renderWithProviders(<Harness />);
    await row(FIRST);
    const count = nodes().length;
    fireEvent.click(screen.getByRole('button', { name: 'Add chapter' }));
    const input = await screen.findByRole('textbox', { name: 'Title' });
    expect(input).toHaveAttribute('placeholder', 'New chapter');
    fireEvent.blur(input);
    await waitFor(() => expect(screen.queryByRole('textbox', { name: 'Title' })).toBeNull());
    expect(nodes()).toHaveLength(count);
  });

  it("registers the selected section's actions as commands, refused with the menu's reasons", async () => {
    renderWithProviders(<Harness />);
    const ids = () => getCommands().map((command) => command.id);
    await screen.findByText(FIRST);
    expect(ids()).toEqual(expect.arrayContaining(['outline.undo', 'outline.addChapter']));
    expect(ids()).not.toContain('outline.rename');

    await select(SECOND);
    await waitFor(() =>
      expect(ids()).toEqual(
        expect.arrayContaining([
          'outline.addChild',
          'outline.propose',
          'outline.rename',
          'outline.brief',
          'outline.lock',
          'outline.moveUp',
          'outline.delete',
        ]),
      ),
    );
    const command = (id: string) => getCommands().find((item) => item.id === id);
    expect(command('outline.undo')?.disabledReason).toBe('Nothing to undo.');

    act(() => command('outline.moveUp')?.run?.());
    await waitFor(() => expect(byTitle(SECOND)?.orderIndex).toBe(0));
    await waitFor(() => expect(command('outline.undo')?.disabledReason).toBeUndefined());

    fireEvent.change(screen.getByRole('textbox', { name: 'Filter outline sections' }), {
      target: { value: 'Quantum' },
    });
    await waitFor(() =>
      expect(command('outline.moveDown')?.disabledReason).toBe(FILTERED_OUTLINE_MESSAGE),
    );
    expect(command('outline.rename')?.disabledReason).toBe(FILTERED_OUTLINE_MESSAGE);
  });
});
