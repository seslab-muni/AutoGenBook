import userEvent from '@testing-library/user-event';
import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { subscribeRunEvents } from '@/api/sse';
import type { OutlineNode, Run } from '@/api/types';
import { db } from '@/mocks/db';
import { seedReviewCard } from '@/mocks/fixtures';
import { server } from '@/mocks/server';
import { renderWithProviders } from '@/test/component-test-utils';
import { useUiStore } from '@/stores/ui-store';
import { DEFAULT_RUN_OPTIONS } from '@/test/run-options-fixture';

import {
  ADD_UNDER_LOCKED_MESSAGE,
  CONTENT_LOCK_LEAF_ONLY_MESSAGE,
  CONTENT_LOCK_NEEDS_CONTENT_MESSAGE,
  LOCK_CONTENT_LABEL,
  UNLOCK_CONTENT_LABEL,
} from '../content-lock';
import { OutlinePane } from './outline-pane';
import { depthLimitMessage } from '../commands';
import { STRUCTURE_LOCKED_MESSAGE } from './outline-row';

// `useProjectRuns` (mounted by `OutlinePane`) keeps a live SSE subscription open for any active run
// via `useRunStream` — mocked the same way as `start-run-dialog.test.tsx`.
vi.mock('@/api/sse', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/api/sse')>();
  return { ...actual, subscribeRunEvents: vi.fn() };
});

const mockedSubscribe = vi.mocked(subscribeRunEvents);

// A chapter with a previous *and* a next sibling, so "Move up", "Move down" and "Indent" are all
// enabled by tree position alone — isolating the run-active gating from position-based disabling.
const PROJECT_ID = 'book-consensus-quantum-2026';
const MIDDLE_CHAPTER_TITLE = 'Quantum State Sharing & Stabilizer Codes';

function seedActiveRun(projectId: string): Run {
  const run: Run = {
    id: 'active-run-1',
    projectId,
    kind: 'full',
    status: 'running',
    options: { ...DEFAULT_RUN_OPTIONS, allowSubdivision: false },
    baseRunId: null,
    targetNodeId: null,
    exitCode: null,
    error: null,
    totalTokens: null,
    totalCostUsd: null,
    resumable: true,
    retryable: false,
    queuedAt: '2026-09-08T00:00:00Z',
    startedAt: '2026-09-08T00:00:01Z',
    finishedAt: null,
  };
  db.runs.set(run.id, run);
  return run;
}

beforeEach(() => {
  mockedSubscribe.mockReset();
  mockedSubscribe.mockReturnValue(vi.fn());
});

function renderPane({
  maxOutlineLevels = 3,
  selectedNodeId = null,
}: { maxOutlineLevels?: number; selectedNodeId?: string | null } = {}) {
  return renderWithProviders(
    <OutlinePane
      projectId={PROJECT_ID}
      maxOutlineLevels={maxOutlineLevels}
      totalPagesBudget={350}
      equationFrequencyLevel={3}
      selectedNodeId={selectedNodeId}
      onSelectNode={() => {}}
      onEditBrief={() => {}}
    />,
  );
}

/** Opens a row's context menu and returns one of its items (the same list as its "More" menu). */
async function menuItem(row: HTMLElement, name: RegExp): Promise<HTMLElement> {
  fireEvent.contextMenu(row.querySelector('[data-row-line]') as HTMLElement);
  return screen.findByRole('menuitem', { name });
}

async function closeMenu() {
  fireEvent.keyDown(await screen.findByRole('menu'), { key: 'Escape' });
  await waitFor(() => expect(screen.queryByRole('menu')).toBeNull());
}

async function findRow(title: string): Promise<HTMLElement> {
  const label = await screen.findByText(title);
  const row = label.closest('[role="treeitem"]');
  if (!row) throw new Error(`could not find a treeitem row for "${title}"`);
  return row as HTMLElement;
}

describe('OutlinePane structural-edit gating (issue #74)', () => {
  it('disables add/delete/move controls and shows an explanation while a run is active', async () => {
    seedActiveRun(PROJECT_ID);
    renderPane();

    // Wait for the active-run query to resolve before asserting on its effects.
    await screen.findByText(STRUCTURE_LOCKED_MESSAGE);

    // Toolbar and empty-outline "author outline" actions.
    expect(screen.getByRole('button', { name: /add chapter/i })).toHaveAttribute(
      'aria-disabled',
      'true',
    );

    // Per-row hover controls (add sub-section / delete) are disabled with the same explanation.
    const rowEl = await findRow(MIDDLE_CHAPTER_TITLE);
    const row = within(rowEl);
    const lockedButtons = row.getAllByTitle(STRUCTURE_LOCKED_MESSAGE);
    expect(lockedButtons.length).toBeGreaterThan(0);
    for (const button of lockedButtons) expect(button).toBeDisabled();

    // The context menu's move/indent/delete items are disabled too, even though this chapter's
    // tree position alone would otherwise allow all of them.
    fireEvent.contextMenu(rowEl.querySelector('[data-row-line]') as HTMLElement);
    expect(await screen.findByRole('menuitem', { name: /^Move up/ })).toHaveAttribute(
      'data-disabled',
      '',
    );
    expect(screen.getByRole('menuitem', { name: /^Move down/ })).toHaveAttribute(
      'data-disabled',
      '',
    );
    expect(screen.getByRole('menuitem', { name: /^Indent/ })).toHaveAttribute('data-disabled', '');
    expect(screen.getByRole('menuitem', { name: /^Delete/ })).toHaveAttribute('data-disabled', '');

    // Rename stays enabled — the backend still allows non-structural edits.
    expect(screen.getByRole('menuitem', { name: /^Rename/ })).not.toHaveAttribute('data-disabled');
  });

  it('leaves the controls enabled and hides the banner when no run is active', async () => {
    renderPane();

    const rowEl = await findRow(MIDDLE_CHAPTER_TITLE);
    const row = within(rowEl);
    expect(screen.getByRole('button', { name: /add chapter/i })).not.toHaveAttribute(
      'aria-disabled',
    );
    expect(screen.queryByText(STRUCTURE_LOCKED_MESSAGE)).not.toBeInTheDocument();
    expect(row.getByTitle('Add sub-section')).not.toBeDisabled();

    fireEvent.contextMenu(rowEl.querySelector('[data-row-line]') as HTMLElement);
    expect(await screen.findByRole('menuitem', { name: /^Move up/ })).not.toHaveAttribute(
      'data-disabled',
    );
    expect(screen.getByRole('menuitem', { name: /^Move down/ })).not.toHaveAttribute(
      'data-disabled',
    );
    expect(screen.getByRole('menuitem', { name: /^Indent/ })).not.toHaveAttribute('data-disabled');
    expect(screen.getByRole('menuitem', { name: /^Delete/ })).not.toHaveAttribute('data-disabled');
  });
});

describe('OutlinePane filter (issue #115)', () => {
  it('prunes the tree to matches and their ancestors, and updates the match count', async () => {
    const { container } = renderPane();
    await findRow(MIDDLE_CHAPTER_TITLE);

    const filterInput = screen.getByRole('textbox', { name: /filter outline sections/i });
    fireEvent.change(filterInput, { target: { value: 'Quantum Byzantine' } });

    // Debounced — wait for the unrelated chapter to be pruned out before asserting further.
    await waitFor(() => {
      expect(
        screen.queryByText('Foundations of Classical Asynchronous Consensus'),
      ).not.toBeInTheDocument();
    });

    // The match itself (its title now rendered as a highlighted, non-`getByText`-friendly span —
    // matched by `data-node-id` instead) and its ancestor chapter stay visible.
    expect(container.querySelector('[data-node-id="sec-2-2"]')).toBeInTheDocument();
    await findRow(MIDDLE_CHAPTER_TITLE);

    expect(screen.getByText('1 of 9 nodes')).toBeInTheDocument();

    // Clearing the filter restores the full tree.
    fireEvent.change(filterInput, { target: { value: '' } });
    await screen.findByText('Foundations of Classical Asynchronous Consensus');
    expect(await screen.findByText('9 nodes')).toBeInTheDocument();
  });

  it('shows a "No sections match" empty state for a query with no hits', async () => {
    renderPane();
    await findRow(MIDDLE_CHAPTER_TITLE);

    const filterInput = screen.getByRole('textbox', { name: /filter outline sections/i });
    fireEvent.change(filterInput, { target: { value: 'no such section exists' } });

    expect(await screen.findByText('No sections match')).toBeInTheDocument();
    expect(screen.getByText('0 of 9 nodes')).toBeInTheDocument();
  });
});

describe('OutlinePane expand all / collapse all (issue #115)', () => {
  it('collapse all hides child rows, expand all restores them', async () => {
    renderPane();
    await findRow(MIDDLE_CHAPTER_TITLE);
    await findRow('Surface Code Syndrome Extraction Cycles');

    fireEvent.click(screen.getByRole('button', { name: 'Collapse all' }));
    expect(screen.queryByText('Surface Code Syndrome Extraction Cycles')).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Expand all' }));
    await findRow('Surface Code Syndrome Extraction Cycles');
  });
});

describe('OutlinePane source-scope pills (issue #138)', () => {
  it('marks own, inherited, and explicit-all scopes, and nothing for unrestricted rows', async () => {
    const setNode = (id: string, patch: Partial<OutlineNode>) =>
      db.outlineNodes.set(id, { ...db.outlineNodes.get(id)!, ...patch });
    setNode('ch-2', {
      sourceScope: 'selected',
      sourceIds: ['file-lamport-1982-source', 'file-castro-liskov-pbft-source'],
    });
    setNode('sec-2-2', { sourceScope: 'all', sourceIds: [] });
    renderPane();

    const chapter = await findRow(MIDDLE_CHAPTER_TITLE);
    expect(within(chapter).getByTitle('2 sources selected on this node')).toHaveTextContent('2');

    const inheriting = await findRow('Surface Code Syndrome Extraction Cycles');
    expect(within(inheriting).getByTitle('2 sources inherited from §2')).toBeInTheDocument();

    const overriding = await findRow('Quantum Byzantine Agreement (QBA) Protocols');
    expect(within(overriding).getByTitle(/Uses all project sources/)).toHaveTextContent('All');

    const unscoped = await findRow('Foundations of Classical Asynchronous Consensus');
    expect(unscoped.querySelector('[data-scope-pill]')).toBeNull();
  });
});

describe('OutlinePane content locks (issue #113)', () => {
  it('disables the lock toggle with a reason on a blank leaf and on a node with children', async () => {
    renderPane();

    const blankLeaf = await findRow('Entanglement-Swapping Mesh Networks');
    const blankToggle = await menuItem(blankLeaf, new RegExp(`^${LOCK_CONTENT_LABEL}`));
    expect(blankToggle).toHaveAttribute('data-disabled', '');
    expect(blankToggle).toHaveAttribute('title', CONTENT_LOCK_NEEDS_CONTENT_MESSAGE);
    await closeMenu();

    const parent = await findRow('Foundations of Classical Asynchronous Consensus');
    const parentToggle = await menuItem(parent, new RegExp(`^${LOCK_CONTENT_LABEL}`));
    expect(parentToggle).toHaveAttribute('data-disabled', '');
    expect(parentToggle).toHaveAttribute('title', CONTENT_LOCK_LEAF_ONLY_MESSAGE);
    await closeMenu();

    // Nothing locked yet: no badge anywhere, no counter, no "Unlock all".
    expect(document.querySelector('[data-content-locked]')).toBeNull();
    expect(screen.queryByTestId('outline-locked-count')).toBeNull();
    expect(screen.queryByRole('button', { name: 'Unlock all' })).toBeNull();
  });

  it('locks a drafted leaf from its menu, then "Unlock all" clears every lock', async () => {
    renderPane();

    const row = await findRow('Formal Safety and Liveness Definitions');
    fireEvent.click(await menuItem(row, new RegExp(`^${LOCK_CONTENT_LABEL}`)));

    await waitFor(() => expect(db.outlineNodes.get('sec-1-1')?.contentLocked).toBe(true));
    const lockedRow = await findRow('Formal Safety and Liveness Definitions');
    // Locked is state on the row, shown at rest (not only on hover); the menu offers the unlock.
    await waitFor(() => expect(lockedRow.querySelector('[data-content-locked]')).not.toBeNull());
    expect(await menuItem(lockedRow, new RegExp(`^${UNLOCK_CONTENT_LABEL}`))).not.toHaveAttribute(
      'data-disabled',
    );
    await closeMenu();
    expect(screen.getByTestId('outline-locked-count')).toHaveTextContent('1 locked');
    // Nothing can be added under a locked leaf (the API 409s it) - the row says why.
    const addChild = within(lockedRow).getByRole('button', { name: 'Add sub-section' });
    expect(addChild).toBeDisabled();
    expect(addChild).toHaveAttribute('title', ADD_UNDER_LOCKED_MESSAGE);

    // A second lock, then the bulk clear from the toolbar.
    const other = await findRow('Byzantine Quorum Intersection & Threshold Bounds');
    fireEvent.click(await menuItem(other, new RegExp(`^${LOCK_CONTENT_LABEL}`)));
    await waitFor(() =>
      expect(screen.getByTestId('outline-locked-count')).toHaveTextContent('2 locked'),
    );

    fireEvent.click(screen.getByRole('button', { name: 'Unlock all' }));
    const dialog = await screen.findByRole('alertdialog');
    expect(dialog).toHaveTextContent('Unlock all 2 locked sections?');
    fireEvent.click(within(dialog).getByRole('button', { name: 'Unlock all' }));

    await waitFor(() => expect(db.outlineNodes.get('sec-1-1')?.contentLocked).toBe(false));
    expect(db.outlineNodes.get('sec-1-2')?.contentLocked).toBe(false);
    await waitFor(() => expect(screen.queryByTestId('outline-locked-count')).toBeNull());
    expect(document.querySelector('[data-content-locked]')).toBeNull();
    expect(screen.queryByRole('button', { name: 'Unlock all' })).toBeNull();
  });
});

describe('OutlinePane add sub-section at the depth limit (issue #258)', () => {
  it('keeps "+" on every row and "Propose sections" in its menu, disabled with the reason at the limit', async () => {
    renderPane({ maxOutlineLevels: 2 });

    // A chapter (level 1) under a two-level limit takes sub-sections.
    const chapter = await findRow('Foundations of Classical Asynchronous Consensus');
    expect(within(chapter).getByRole('button', { name: 'Add sub-section' })).toBeEnabled();

    // A section at level 2 is at the limit: the "+" is there, disabled, saying why.
    const section = await findRow('Formal Safety and Liveness Definitions');
    const button = within(section).getByRole('button', { name: 'Add sub-section' });
    expect(button).toBeDisabled();
    expect(button).toHaveAttribute('title', depthLimitMessage(2));

    // The context menu offers the same, disabled with the same reason, and choosing it does nothing.
    fireEvent.contextMenu(section.querySelector('[data-row-line]') as HTMLElement);
    for (const name of [/^Add sub-section/, /^Propose sections/]) {
      const item = await screen.findByRole('menuitem', { name });
      expect(item).toHaveAttribute('data-disabled', '');
      expect(item).toHaveAttribute('title', depthLimitMessage(2));
    }
    fireEvent.click(screen.getByRole('menuitem', { name: /^Add sub-section/ }));
    expect(screen.queryByRole('textbox', { name: 'Title' })).toBeNull();
  });

  it('an active run is the reason shown even at the depth limit', async () => {
    seedActiveRun(PROJECT_ID);
    renderPane({ maxOutlineLevels: 1 });
    await screen.findByText(STRUCTURE_LOCKED_MESSAGE);
    const chapter = await findRow(MIDDLE_CHAPTER_TITLE);
    expect(within(chapter).getByRole('button', { name: 'Add sub-section' })).toHaveAttribute(
      'title',
      STRUCTURE_LOCKED_MESSAGE,
    );
  });

  it('a one-level outline shows every chapter\'s "+" disabled, not missing', async () => {
    renderPane({ maxOutlineLevels: 1 });
    const chapter = await findRow(MIDDLE_CHAPTER_TITLE);
    const add = within(chapter).getByRole('button', { name: 'Add sub-section' });
    expect(add).toBeDisabled();
    expect(add).toHaveAttribute('title', depthLimitMessage(1));
    expect(depthLimitMessage(1)).toBe('Outline depth is 1 level (project settings)');
  });
});

describe('OutlinePane row layout: the status, the actions, two densities', () => {
  const LEAF = 'Formal Safety and Liveness Definitions';
  const STATUS_NAMES: Record<string, string> = {
    not_started: 'Not started',
    drafting: 'Drafting',
    review_ready: 'Review ready',
    compiled: 'Compiled',
  };
  afterEach(() => useUiStore.getState().setOutlineDensity('normal'));

  it('normal rows are two lines: number and title, then the status and the actions side by side', async () => {
    renderPane();
    const row = await findRow(LEAF);
    const line = row.querySelector<HTMLElement>('[data-row-line]')!;
    expect(line).toHaveClass('h-14');
    // Nothing swaps: no shared slot, the status always shown, the actions in a place of their own.
    expect(row.querySelector('[data-row-slot]')).toBeNull();
    const status = row.querySelector<HTMLElement>('[data-row-status]')!;
    const actionsEl = row.querySelector<HTMLElement>('[data-row-actions]')!;
    const name = STATUS_NAMES[db.outlineNodes.get('sec-1-1')!.status]!;
    expect(status).toHaveTextContent(name);
    expect(within(status).getByRole('img', { name })).toBeInTheDocument();
    expect(status).toHaveClass('flex');
    expect(status.className).not.toMatch(/hidden/);
    expect(actionsEl).toHaveClass('hidden', 'group-hover:flex');
    expect(actionsEl.className).not.toMatch(/focus/);
    // The title has the first line to itself; the status, actions and pages share the second.
    const title = within(row).getByText(LEAF);
    expect(title.parentElement).not.toContainElement(status);
    expect(status.parentElement).toContainElement(actionsEl);
    expect(status.parentElement).toContainElement(
      within(row).getByRole('spinbutton', { name: 'Pages' }),
    );
  });

  it('dense rows show the status at rest and swap it for three actions, never both', async () => {
    useUiStore.getState().setOutlineDensity('dense');
    renderPane();
    const row = await findRow(LEAF);
    const slot = row.querySelector<HTMLElement>('[data-row-slot]')!;
    const status = slot.querySelector<HTMLElement>('[data-row-status]')!;
    const actionsEl = slot.querySelector<HTMLElement>('[data-row-actions]')!;

    // The status, as a badge and (where the line is narrow) as a dot with the same accessible name.
    const name = STATUS_NAMES[db.outlineNodes.get('sec-1-1')!.status]!;
    expect(status).toHaveTextContent(name);
    expect(within(status).getByRole('img', { name })).toBeInTheDocument();

    // At hand on the row: add a sub-section, the brief, and everything else under "More".
    expect(
      within(actionsEl)
        .getAllByRole('button')
        .map((button) => button.getAttribute('aria-label')),
    ).toEqual(['Add sub-section', 'Brief', 'More']);
    for (const gone of ['Propose sections', 'Delete', LOCK_CONTENT_LABEL]) {
      expect(within(row).queryByRole('button', { name: gone })).toBeNull();
    }

    // Exactly one face is shown: the actions are hidden at rest and shown on hover, the status the
    // other way round (`display`, so the hidden one is not hit-tested nor read). Keyboard focus swaps
    // nothing: a keyboard or screen-reader user on the row keeps its status.
    expect(actionsEl).toHaveClass('hidden', 'group-hover:flex');
    expect(status).toHaveClass('flex', 'group-hover:hidden');
    expect(actionsEl.className).not.toMatch(/focus/);
    expect(status.className).not.toMatch(/focus/);
    expect(status).not.toHaveClass('hidden');
    expect(slot).not.toHaveAttribute('title');
  });

  it('where a finger may be the input, the selected (tapped) row shows its actions', async () => {
    // A finger cannot hover (issue #476): `any-pointer-coarse` holds on a touch screen, a tablet
    // with a trackpad and a touchscreen laptop; the mouse still hovers any row.
    for (const density of ['dense', 'normal'] as const) {
      useUiStore.getState().setOutlineDensity(density);
      const { unmount } = renderPane({ selectedNodeId: 'sec-1-1' });
      const selected = await findRow(LEAF);
      const other = await findRow('Byzantine Quorum Intersection & Threshold Bounds');
      expect(selected.querySelector('[data-row-actions]')).toHaveClass(
        'hidden',
        'group-hover:flex',
        'any-pointer-coarse:flex',
      );
      expect(other.querySelector('[data-row-actions]')).not.toHaveClass('any-pointer-coarse:flex');
      // A dense row's one slot: the status gives way to them on screen, and is still read (the
      // selected row is the one the keyboard and a screen reader are on).
      const status = selected.querySelector('[data-row-status]');
      if (density === 'dense') expect(status).toHaveClass('any-pointer-coarse:sr-only');
      else expect(status).not.toHaveClass('any-pointer-coarse:sr-only');
      expect(status!.className).not.toMatch(/any-pointer-coarse:hidden/);
      expect(other.querySelector('[data-row-status]')).not.toHaveClass(
        'any-pointer-coarse:sr-only',
      );
      unmount();
    }
  });

  it('"More" opens the row menu and keeps the actions shown while it is open', async () => {
    const user = userEvent.setup();
    useUiStore.getState().setOutlineDensity('dense');
    renderPane();
    const row = await findRow(LEAF);
    await user.click(within(row).getByRole('button', { name: 'More' }));

    const menu = await screen.findByRole('menu');
    expect(
      within(menu)
        .getAllByRole('menuitem')
        .map((item) => item.textContent?.replace(/(F2|Alt\+.*|Del)$/, '')),
    ).toEqual([
      'Add sub-section',
      'Propose sections',
      'Rename',
      'Edit brief',
      LOCK_CONTENT_LABEL,
      'Move up',
      'Move down',
      'Outdent',
      'Indent',
      'Delete',
    ]);
    const slot = row.querySelector<HTMLElement>('[data-row-slot]')!;
    expect(slot.querySelector('[data-row-actions]')).toHaveClass('flex');
    expect(slot.querySelector('[data-row-actions]')).not.toHaveClass('hidden');
    expect(slot.querySelector('[data-row-status]')).toHaveClass('hidden');
  });

  it('in normal rows an open "More" keeps the actions shown and the status too', async () => {
    const user = userEvent.setup();
    renderPane();
    const row = await findRow(LEAF);
    await user.click(within(row).getByRole('button', { name: 'More' }));
    await screen.findByRole('menu');
    expect(row.querySelector('[data-row-actions]')).not.toHaveClass('hidden');
    expect(row.querySelector('[data-row-status]')).not.toHaveClass('hidden');
  });

  it('while renaming, the row shows its status but no actions and no page budget', async () => {
    renderPane();
    const row = await findRow(LEAF);
    fireEvent.contextMenu(row.querySelector('[data-row-line]') as HTMLElement);
    fireEvent.click(await screen.findByRole('menuitem', { name: /^Rename/ }));
    await within(row).findByRole('textbox', { name: 'Title' });
    expect(row.querySelector('[data-row-actions]')).toBeNull();
    expect(within(row).queryByRole('spinbutton', { name: 'Pages' })).toBeNull();
    expect(row.querySelector('[data-row-status]')).not.toHaveClass('group-hover:hidden');
  });

  it('a new row being named shows nothing on its right', async () => {
    renderPane();
    await findRow(LEAF);
    fireEvent.click(screen.getByRole('button', { name: 'Add chapter' }));
    const input = await screen.findByRole('textbox', { name: 'Title' });
    const pending = input.closest<HTMLElement>('[role="treeitem"]')!;
    expect(pending.querySelector('[data-row-slot]')).toBeNull();
    expect(within(pending).queryByRole('spinbutton', { name: 'Pages' })).toBeNull();
  });

  it('a hidden control carries no tooltip of its own on the row line', async () => {
    renderPane();
    const row = await findRow(LEAF);
    // Every title on the row belongs to the element it describes: the page budget's sits on the
    // page budget itself, none on the slot or the line.
    expect(within(row).getByRole('spinbutton', { name: 'Pages' })).toHaveAttribute(
      'title',
      'Pages',
    );
    expect(row.querySelector('[data-row-line]')).not.toHaveAttribute('title');
    expect(row.querySelector('[data-row-status]')).not.toHaveAttribute('title');
  });

  it('after a "More" item or Escape, focus is back on the selected row; More neither selects nor renames', async () => {
    const user = userEvent.setup();
    const onSelectNode = vi.fn();
    renderWithProviders(
      <OutlinePane
        projectId={PROJECT_ID}
        maxOutlineLevels={3}
        totalPagesBudget={350}
        equationFrequencyLevel={3}
        selectedNodeId="ch-1"
        onSelectNode={onSelectNode}
        onEditBrief={() => {}}
      />,
    );
    const row = await findRow(LEAF);
    // The menu's row is not the selected one: the tree's keys must keep acting on the selected row.
    const selected = await findRow('Foundations of Classical Asynchronous Consensus');
    await user.click(within(row).getByRole('button', { name: 'More' }));
    await screen.findByRole('menu');
    expect(onSelectNode).not.toHaveBeenCalled();
    expect(within(row).queryByRole('textbox', { name: 'Title' })).toBeNull();

    await user.keyboard('{Escape}');
    await waitFor(() => expect(screen.queryByRole('menu')).toBeNull());
    await waitFor(() => expect(selected).toHaveFocus());

    await user.click(within(row).getByRole('button', { name: 'More' }));
    await user.click(await screen.findByRole('menuitem', { name: /^Move down/ }));
    await waitFor(() => expect(screen.queryByRole('menu')).toBeNull());
    await waitFor(() => expect(selected).toHaveFocus());
  });

  it('a right-click inside the open "More" menu opens no second menu', async () => {
    const user = userEvent.setup();
    renderPane();
    const row = await findRow(LEAF);
    await user.click(within(row).getByRole('button', { name: 'More' }));
    const item = await screen.findByRole('menuitem', { name: /^Rename/ });
    fireEvent.contextMenu(item);
    expect(screen.getAllByRole('menu')).toHaveLength(1);
  });

  it('Shift+F10 / the menu key on a focused row opens its menu', async () => {
    renderPane();
    const row = await findRow(LEAF);
    row.focus();
    fireEvent.keyDown(row, { key: 'F10', shiftKey: true });
    const menu = await screen.findByRole('menu');
    expect(within(menu).getByRole('menuitem', { name: /^Propose sections/ })).toBeInTheDocument();
    fireEvent.keyDown(menu, { key: 'Escape' });
    await waitFor(() => expect(screen.queryByRole('menu')).toBeNull());

    // A browser's own keyboard `contextmenu`, fired on the focused row itself, opens it too.
    fireEvent.contextMenu(row);
    expect(await screen.findByRole('menu')).toBeInTheDocument();
  });

  it('while a run drafts a row, the spinner stands in for its status (one face, the slot keeps its width)', async () => {
    seedActiveRun(PROJECT_ID);
    renderPane();
    await screen.findByText(STRUCTURE_LOCKED_MESSAGE);
    const row = await findRow(LEAF);
    const status = row.querySelector<HTMLElement>('[data-row-status]')!;
    await within(status).findByRole('img', { name: 'Generating' });
    expect(within(status).queryByText(/Not started|Drafting|Review ready|Compiled/)).toBeNull();
  });
});

describe('OutlinePane drag and drop (issue #294)', () => {
  const LEAF = 'Formal Safety and Liveness Definitions';
  const OTHER = 'Byzantine Quorum Intersection & Threshold Bounds';

  it('a row is dragged by its handle only: a pointer-only grip, not the line', async () => {
    renderPane();
    const row = await findRow(LEAF);
    const handle = row.querySelector<HTMLElement>('[data-drag-handle]')!;
    expect(handle).toHaveAttribute('draggable', 'true');
    expect(handle).toHaveAttribute('aria-hidden', 'true');
    // Normal density (the default): 24 px wide, the row's full height.
    expect(handle).toHaveClass('cursor-grab', 'active:cursor-grabbing', 'w-6', 'inset-y-0');
    // Out of the accessibility tree and the tab order: keyboard moves are Alt+arrows.
    expect(within(row).queryByRole('button', { name: /drag/i })).toBeNull();
    expect(row.querySelector('[data-row-line]')).not.toHaveAttribute('draggable');
  });

  it('offers no handle while a run is active', async () => {
    seedActiveRun(PROJECT_ID);
    renderPane();
    await screen.findByText(STRUCTURE_LOCKED_MESSAGE);
    const row = await findRow(LEAF);
    expect(row.querySelector('[data-drag-handle]')).toBeNull();
  });

  it('offers no handle while its title is typed', async () => {
    renderPane();
    const row = await findRow(LEAF);
    fireEvent.contextMenu(row.querySelector('[data-row-line]') as HTMLElement);
    fireEvent.click(await screen.findByRole('menuitem', { name: /^Rename/ }));
    await within(row).findByRole('textbox', { name: 'Title' });
    expect(row.querySelector('[data-drag-handle]')).toBeNull();
  });

  it('dragging a row dims it, shows where it lands, and dropping moves it there', async () => {
    renderPane();
    const source = await findRow(OTHER);
    const target = await findRow('Surface Code Syndrome Extraction Cycles');
    const handle = source.querySelector<HTMLElement>('[data-drag-handle]')!;
    fireEvent.dragStart(handle, { dataTransfer: { setData: () => {}, setDragImage: () => {} } });
    await waitFor(() => expect(source.querySelector('[data-row-line]')).toHaveClass('opacity-40'));

    // jsdom has no pointer coordinates on drag events: this lands in the lower half, beside the row.
    const line = target.querySelector<HTMLElement>('[data-row-line]')!;
    const dataTransfer = { dropEffect: 'none' };
    fireEvent.dragOver(line, { dataTransfer });
    await waitFor(() => expect(target.querySelector('[data-drop-line]')).not.toBeNull());
    expect(target.querySelector('[data-drop-line]')).toHaveAttribute('data-drop-line', 'after');
    expect(dataTransfer.dropEffect).toBe('move');

    const targetNode = [...db.outlineNodes.values()].find(
      (node) => node.title === 'Surface Code Syndrome Extraction Cycles',
    )!;
    fireEvent.drop(line);
    await waitFor(() => {
      const moved = db.outlineNodes.get('sec-1-2');
      expect(moved?.parentId).toBe(targetNode.parentId);
      expect(moved?.orderIndex).toBe(targetNode.orderIndex + 1);
    });
    fireEvent.dragEnd(handle);
    await waitFor(() => expect(document.querySelector('[data-row-line].opacity-40')).toBeNull());
  });

  it('an invalid target (into its own subtree) shows no line and refuses the drop', async () => {
    renderPane();
    const chapter = await findRow('Foundations of Classical Asynchronous Consensus');
    const child = await findRow(LEAF);
    const handle = chapter.querySelector<HTMLElement>('[data-drag-handle]')!;
    fireEvent.dragStart(handle, { dataTransfer: { setData: () => {}, setDragImage: () => {} } });
    const line = child.querySelector<HTMLElement>('[data-row-line]')!;
    const dataTransfer = { dropEffect: 'move' };
    fireEvent.dragOver(line, { dataTransfer });
    expect(dataTransfer.dropEffect).toBe('none');
    expect(child.querySelector('[data-drop-line]')).toBeNull();
    expect(child.querySelector('[data-row-line]')).not.toHaveAttribute('data-drop');
  });

  async function startDrag(title: string) {
    const row = await findRow(title);
    fireEvent.dragStart(row.querySelector<HTMLElement>('[data-drag-handle]')!, {
      dataTransfer: { setData: () => {}, setDragImage: () => {} },
    });
    await waitFor(() => expect(row.querySelector('[data-row-line]')).toHaveClass('opacity-40'));
    return row;
  }

  it('just below an open section the row goes in as its first sub-section', async () => {
    renderPane();
    await startDrag(OTHER);
    // Chapter 2 is open with sub-sections; jsdom puts the pointer in the lower half.
    const chapter = await findRow(MIDDLE_CHAPTER_TITLE);
    const line = chapter.querySelector<HTMLElement>('[data-row-line]')!;
    fireEvent.dragOver(line, { dataTransfer: { dropEffect: 'none' } });
    await waitFor(() =>
      expect(chapter.querySelector('[data-drop-line]')).toHaveAttribute('data-drop-line', 'first'),
    );
    fireEvent.drop(line);
    await waitFor(() =>
      expect(db.outlineNodes.get('sec-1-2')).toMatchObject({ parentId: 'ch-2', orderIndex: 0 }),
    );
  });

  it('a drop on its own place sends nothing', async () => {
    const writes: string[] = [];
    const listen = ({ request }: { request: Request }) => {
      if (request.method !== 'GET') writes.push(`${request.method} ${request.url}`);
    };
    server.events.on('request:start', listen);
    renderPane();
    await startDrag(OTHER);
    const before = { ...db.outlineNodes.get('sec-1-2') };
    // After its previous sibling is where it already is.
    const previous = await findRow(LEAF);
    const line = previous.querySelector<HTMLElement>('[data-row-line]')!;
    fireEvent.dragOver(line, { dataTransfer: { dropEffect: 'none' } });
    fireEvent.drop(line);
    await new Promise((resolve) => setTimeout(resolve, 100));
    expect(db.outlineNodes.get('sec-1-2')).toMatchObject({
      parentId: before.parentId,
      orderIndex: before.orderIndex,
    });
    expect(writes).toEqual([]);
    server.events.removeListener('request:start', listen);
  });

  it('dragged over nothing, no mark stays; below the last row it goes last among the chapters', async () => {
    renderPane();
    await startDrag(OTHER);
    const target = await findRow('Surface Code Syndrome Extraction Cycles');
    fireEvent.dragOver(target.querySelector<HTMLElement>('[data-row-line]')!, {
      dataTransfer: { dropEffect: 'none' },
    });
    await waitFor(() => expect(target.querySelector('[data-drop-line]')).not.toBeNull());
    fireEvent.dragOver(screen.getByRole('tree'));
    await waitFor(() => expect(document.querySelector('[data-drop-line]')).toBeNull());

    const end = document.querySelector<HTMLElement>('[data-drop-end]')!;
    fireEvent.dragOver(end, { dataTransfer: { dropEffect: 'none' } });
    await waitFor(() => expect(end.querySelector('[data-drop-line="end"]')).not.toBeNull());
    fireEvent.drop(end);
    const chapters = () =>
      [...db.outlineNodes.values()].filter(
        (node) => node.projectId === PROJECT_ID && node.parentId === null,
      );
    await waitFor(() =>
      expect(db.outlineNodes.get('sec-1-2')).toMatchObject({
        parentId: null,
        orderIndex: chapters().length - 1,
      }),
    );
  });

  it('the dragged row hides its actions and dims its sub-sections; it never opens itself', async () => {
    const now = vi.spyOn(performance, 'now');
    renderPane();
    const chapter = await findRow(MIDDLE_CHAPTER_TITLE);
    const collapse = within(chapter).queryByRole('button', { name: 'Collapse' });
    if (collapse) fireEvent.click(collapse);
    await waitFor(() =>
      expect(screen.queryByText('Surface Code Syndrome Extraction Cycles')).toBeNull(),
    );
    await startDrag(MIDDLE_CHAPTER_TITLE);
    expect(chapter.querySelector('[data-row-actions]')).toBeNull();

    const line = chapter.querySelector<HTMLElement>('[data-row-line]')!;
    now.mockReturnValue(1000);
    fireEvent.dragOver(line, { dataTransfer: { dropEffect: 'none' } });
    now.mockReturnValue(5000);
    fireEvent.dragOver(line, { dataTransfer: { dropEffect: 'none' } });
    expect(screen.queryByText('Surface Code Syndrome Extraction Cycles')).toBeNull();
    now.mockRestore();
  });

  it('resting on a collapsed section it can go into opens it', async () => {
    const now = vi.spyOn(performance, 'now');
    renderPane();
    const chapter = await findRow(MIDDLE_CHAPTER_TITLE);
    const collapse = within(chapter).queryByRole('button', { name: 'Collapse' });
    if (collapse) fireEvent.click(collapse);
    await waitFor(() =>
      expect(screen.queryByText('Surface Code Syndrome Extraction Cycles')).toBeNull(),
    );
    await startDrag(LEAF);
    const line = chapter.querySelector<HTMLElement>('[data-row-line]')!;
    now.mockReturnValue(1000);
    fireEvent.dragOver(line, { dataTransfer: { dropEffect: 'none' } });
    now.mockReturnValue(1300);
    fireEvent.dragOver(line, { dataTransfer: { dropEffect: 'none' } });
    expect(screen.queryByText('Surface Code Syndrome Extraction Cycles')).toBeNull();
    now.mockReturnValue(1700);
    fireEvent.dragOver(line, { dataTransfer: { dropEffect: 'none' } });
    expect(await screen.findByText('Surface Code Syndrome Extraction Cycles')).toBeInTheDocument();
    now.mockRestore();
  });

  it('the footer switches the rows between normal and dense; handles and actions are 24 px in both', async () => {
    renderPane();
    const row = await findRow(LEAF);
    const toggle = screen.getByRole('button', { name: 'Dense rows' });
    expect(toggle).toHaveAttribute('aria-pressed', 'false');
    expect(row.querySelector('[data-row-line]')).toHaveClass('h-14', 'gap-2');
    expect(row.querySelector('[data-drag-handle]')).toHaveClass('w-6');
    // Every row action is a 24 px target (14 px icon + 5 px padding), in both densities.
    for (const button of within(row).getAllByRole('button', { name: /Add sub-section|Brief|More/ }))
      expect(button).toHaveClass('p-[5px]');

    fireEvent.click(toggle);
    await waitFor(() => expect(toggle).toHaveAttribute('aria-pressed', 'true'));
    const dense = await findRow(LEAF);
    expect(dense.querySelector('[data-row-line]')).toHaveClass('h-7', 'gap-1.5');
    expect(dense.querySelector('[data-drag-handle]')).toHaveClass('w-6');
    for (const button of within(dense).getAllByRole('button', {
      name: /Add sub-section|Brief|More/,
    }))
      expect(button).toHaveClass('p-[5px]');
    fireEvent.click(toggle);
    await waitFor(() => expect(toggle).toHaveAttribute('aria-pressed', 'false'));
  });
});

describe('OutlinePane review at a glance (issue #310)', () => {
  /** Open review cards on a section; the mock API counts them into the outline like the real one. */
  function seedIssues(nodeId: string, major: number, minor: number) {
    const node = db.outlineNodes.get(nodeId)!;
    const severities = [
      ...Array<'major'>(major).fill('major'),
      ...Array<'minor'>(minor).fill('minor'),
    ];
    for (const severity of severities)
      seedReviewCard(
        node,
        { type: 'coverage', severity, description: 'An issue.', requiredFix: 'Fix it.' },
        null,
      );
  }

  it('the status badge says the worst open severity; a chapter sums the sections below it', async () => {
    seedIssues('sec-1-1', 2, 1);
    seedIssues('sec-1-2', 0, 3);
    renderPane();
    const leaf = await findRow('Formal Safety and Liveness Definitions');
    const status = leaf.querySelector<HTMLElement>('[data-row-status]')!;
    // Word and shape, the full count for assistive tech (the badge and the narrow-pane dot).
    expect(status.querySelector('[data-review-severity="major"]')).toHaveTextContent('2 major');
    expect(
      within(status).getByRole('img', { name: '2 major and 1 minor review issues open' }),
    ).toBeInTheDocument();
    expect(leaf).toHaveTextContent('2 major and 1 minor review issues open');

    const minorOnly = await findRow('Byzantine Quorum Intersection & Threshold Bounds');
    expect(minorOnly.querySelector('[data-review-severity="minor"]')).toHaveTextContent('3 minor');

    const chapter = await findRow('Foundations of Classical Asynchronous Consensus');
    expect(chapter).toHaveTextContent('2 major and 4 minor review issues open');

    // Nothing open: the plain status.
    const clean = await findRow('Surface Code Syndrome Extraction Cycles');
    expect(clean.querySelector('[data-review-severity]')).toBeNull();
  });

  it('the pill with the totals shows only the sections with open issues, and the keys walk only those', async () => {
    seedIssues('sec-1-1', 1, 0);
    seedIssues('sec-2-2', 0, 2);
    const onSelectNode = vi.fn();
    renderWithProviders(
      <OutlinePane
        projectId={PROJECT_ID}
        maxOutlineLevels={3}
        totalPagesBudget={350}
        equationFrequencyLevel={3}
        selectedNodeId="sec-1-1"
        onSelectNode={onSelectNode}
        onEditBrief={() => {}}
      />,
    );
    // Named by its content (issue #385); jsdom's name computation drops the spaces at the edges of
    // the screen-reader-only words, a browser keeps them (the e2e a11y spec checks the exact name).
    const pill = await screen.findByRole('button', {
      name: /^Show only sections with open review issues:\s*1\s*major,\s*2\s*minor$/,
    });
    expect(pill).not.toHaveAttribute('aria-label');
    expect(pill).toHaveTextContent('Show only sections with open review issues: 1 major, 2 minor', {
      normalizeWhitespace: false,
    });
    expect(pill).toHaveAttribute('aria-pressed', 'false');
    await userEvent.click(pill);
    expect(pill).toHaveAttribute('aria-pressed', 'true');

    expect(screen.queryByText('Byzantine Quorum Intersection & Threshold Bounds')).toBeNull();
    expect(screen.queryByText('Surface Code Syndrome Extraction Cycles')).toBeNull();
    const shown = screen.getAllByRole('treeitem').map((row) => row.dataset['nodeId']);
    expect(shown).toEqual(['ch-1', 'sec-1-1', 'ch-2', 'sec-2-2']);
    expect(screen.getByText('2 of', { exact: false })).toBeInTheDocument();

    // ArrowDown from 1.1 goes to the next row shown (chapter 2), not to the hidden 1.2.
    const row = await findRow('Formal Safety and Liveness Definitions');
    row.focus();
    fireEvent.keyDown(row, { key: 'ArrowDown' });
    expect(onSelectNode).toHaveBeenLastCalledWith('ch-2');
    // Left on an open chapter goes to... nothing to collapse while filtered: it stays open.
    const chapter = await findRow('Quantum State Sharing & Stabilizer Codes');
    fireEvent.keyDown(chapter, { key: 'ArrowLeft' });
    expect(await findRow('Quantum Byzantine Agreement (QBA) Protocols')).toBeInTheDocument();
    // Left on a section goes to its chapter.
    const section = await findRow('Quantum Byzantine Agreement (QBA) Protocols');
    fireEvent.keyDown(section, { key: 'ArrowLeft' });
    expect(onSelectNode).toHaveBeenLastCalledWith('ch-2');

    // Nothing moves while filtered.
    const moveDown = await menuItem(row, /^Move down/);
    expect(moveDown).toHaveAttribute('aria-disabled', 'true');

    await userEvent.keyboard('{Escape}');
    await userEvent.click(pill);
    expect(
      await screen.findByText('Byzantine Quorum Intersection & Threshold Bounds'),
    ).toBeInTheDocument();
  });

  it('combines with the text filter', async () => {
    seedIssues('sec-1-1', 1, 0);
    renderPane();
    await userEvent.click(
      await screen.findByRole('button', { name: /Show only sections with open review issues/ }),
    );
    // The text matches only chapter 2, whose sections have no issues: nothing is left.
    await userEvent.type(
      screen.getByRole('textbox', { name: 'Filter outline sections' }),
      'Quantum',
    );
    expect(await screen.findByText('No sections match')).toBeInTheDocument();
    await userEvent.clear(screen.getByRole('textbox', { name: 'Filter outline sections' }));
    expect(await findRow('Formal Safety and Liveness Definitions')).toBeInTheDocument();
  });

  it('a dense row shows the review in its status slot', async () => {
    seedIssues('sec-1-1', 0, 2);
    useUiStore.getState().setOutlineDensity('dense');
    renderPane();
    const row = await findRow('Formal Safety and Liveness Definitions');
    const slot = row.querySelector<HTMLElement>('[data-row-slot]')!;
    expect(slot.querySelector('[data-review-severity="minor"]')).toHaveTextContent('2 minor');
    useUiStore.getState().setOutlineDensity('normal');
  });

  it('no pill without open issues', async () => {
    renderPane();
    await findRow('Formal Safety and Liveness Definitions');
    expect(screen.queryByRole('button', { name: /open review issues/ })).toBeNull();
  });
});
