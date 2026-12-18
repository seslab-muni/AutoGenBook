import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { useState } from 'react';
import { describe, expect, it, vi } from 'vitest';

import { db } from '@/mocks/db';
import { renderWithProviders } from '@/test/component-test-utils';

import { OutlinePane } from './outline-pane';

vi.mock('@/api/sse', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/api/sse')>();
  return { ...actual, subscribeRunEvents: vi.fn(() => vi.fn()) };
});

const PROJECT_ID = 'book-consensus-quantum-2026';
const FIRST = 'Foundations of Classical Asynchronous Consensus';
const SECOND = 'Quantum State Sharing & Stabilizer Codes';

function Harness({ budget = 420 }: { budget?: number }) {
  const [selected, setSelected] = useState<string | null>(null);
  return (
    <OutlinePane
      projectId={PROJECT_ID}
      maxOutlineLevels={3}
      totalPagesBudget={budget}
      equationFrequencyLevel={3}
      selectedNodeId={selected}
      onSelectNode={setSelected}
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

async function select(title: string): Promise<HTMLElement> {
  fireEvent.click(await row(title));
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
    const first = await row(FIRST);
    const pages = within(first).getByRole('spinbutton', { name: 'Pages' });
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
});
