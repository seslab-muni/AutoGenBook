import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it } from 'vitest';

import { db } from '@/mocks/db';
import { seedReviewCard } from '@/mocks/fixtures';
import { seedEvidence } from '@/features/editor/__fixtures__/citation-evidence';
import { useUiStore } from '@/stores/ui-store';
import { renderRouterApp } from '@/test/router-test-utils';

const LONG = { timeout: 10000 };

beforeEach(() => {
  useUiStore.setState({ outlineOpen: true, activeModal: null, exportFormat: null });
});

function seed(nodeId: string, severity: 'major' | 'minor', type: string, description: string) {
  seedReviewCard(
    db.outlineNodes.get(nodeId)!,
    { type, severity, description, requiredFix: 'Fix it.' },
    null,
  );
}

async function openOverview() {
  const user = userEvent.setup();
  const app = renderRouterApp('/p/book-consensus-quantum-2026');
  await screen.findByRole('tree', { name: 'Outline' }, LONG);
  await user.click(screen.getByRole('button', { name: 'Review overview' }));
  const dialog = await screen.findByRole('dialog', { name: 'Review' });
  return { user, dialog, ...app };
}

describe('the review overview (issue #310)', () => {
  it('shows the totals, the types and one tree table; open issues by default, then all', async () => {
    seed('sec-1-1', 'major', 'grounding', 'The date has no source.');
    seed('sec-1-1', 'minor', 'style', 'A filler sentence.');
    seed('sec-2-2', 'minor', 'consistency:term', 'Two names for one thing.');
    const { user, dialog } = await openOverview();

    const types = await within(dialog).findByRole('region', { name: 'Open by type' });
    expect(
      within(types)
        .getAllByRole('listitem')
        .map((li) => li.textContent),
    ).toEqual(['Grounding1major', 'Consistency1minor', 'Style1minor']);

    const table = within(dialog).getByRole('table', { name: 'Sections' });
    const rowNames = () =>
      within(table)
        .getAllByRole('rowheader')
        .map((cell) => cell.textContent);
    // Open issues: only the branches with something open, chapters summing their sections.
    await waitFor(() =>
      expect(rowNames()).toEqual([
        '1Foundations of Classical Asynchronous Consensus',
        '1.1Formal Safety and Liveness Definitions',
        '2Quantum State Sharing & Stabilizer Codes',
        '2.2Quantum Byzantine Agreement (QBA) Protocols',
      ]),
    );
    const leaf = within(table).getAllByRole('row')[2]!;
    expect(
      within(leaf)
        .getAllByRole('cell')
        .map((c) => c.textContent),
    ).toEqual(expect.arrayContaining(['1', '1', 'Grounding The date has no source.']));

    // A chapter that opens says so, and closes.
    const collapse = within(table).getByRole('button', {
      name: 'Collapse 1 Foundations of Classical Asynchronous Consensus',
    });
    expect(collapse).toHaveAttribute('aria-expanded', 'true');
    await user.click(collapse);
    expect(rowNames()).toHaveLength(3);

    await user.click(within(dialog).getByRole('button', { name: /^All/ }));
    expect(within(dialog).getByRole('button', { name: /^All/ })).toHaveAttribute(
      'aria-pressed',
      'true',
    );
    expect(rowNames().length).toBeGreaterThan(4);
    await user.click(within(dialog).getByRole('button', { name: 'Expand all' }));
    expect(rowNames()).toContain('1.2Byzantine Quorum Intersection & Threshold Bounds');
    await user.click(within(dialog).getByRole('button', { name: 'Collapse all' }));
    expect(rowNames().every((name) => !name?.includes('.'))).toBe(true);
  });

  it('with nothing open it shows all sections, and says only what is not reviewed', async () => {
    const { dialog } = await openOverview();
    const table = await within(dialog).findByRole('table', { name: 'Sections' });
    expect(within(dialog).getByRole('button', { name: /^Open issues/ })).toBeDisabled();
    expect(within(dialog).getByRole('button', { name: /^All/ })).toHaveAttribute(
      'aria-pressed',
      'true',
    );
    expect(within(table).queryByText('Nothing open')).toBeNull();
  });

  it('shows what the revision fixed where the reviews carry the numbers', async () => {
    const node = db.outlineNodes.get('sec-1-1')!;
    db.outlineNodes.set('sec-1-1', {
      ...node,
      reviewSummary: {
        okToKeep: true,
        issueCount: 0,
        suggestedEdits: [],
        retrievalQueries: [],
        reviewedAt: '2026-12-24T10:00:00Z',
        revisionRounds: 1,
        raisedIssues: 3,
        fixedIssues: 2,
      },
    });
    const { dialog, user } = await openOverview();
    const card = await within(dialog).findByRole('heading', { name: 'Fixed by revision' });
    expect(card.parentElement).toHaveTextContent('2of 3 raised');
    await user.click(within(dialog).getByRole('button', { name: /^All/ }));
    const table = within(dialog).getByRole('table', { name: 'Sections' });
    const row = within(table).getByRole('rowheader', { name: /1\.1/ }).closest('tr')!;
    expect(within(row).getAllByRole('cell')[3]).toHaveTextContent('2');
    // A section reviewed before the rounds were kept has no number.
    const other = within(table).getByRole('rowheader', { name: /1\.2/ }).closest('tr')!;
    expect(within(other).getAllByRole('cell')[3]).toHaveTextContent('No data');
  });

  it('keeps a long type and a long description to a compact cell, and every type label whole', async () => {
    const description = `${'Section 6 re-explains the distinction at length. '.repeat(8)}`.trim();
    expect(description.length).toBeGreaterThan(390);
    seed('sec-2-2', 'major', 'consistency:duplicated coverage', description);
    seed('sec-2-2', 'minor', 'consistency:term', 'Two names for one thing.');
    seed('sec-1-1', 'minor', 'coverage', 'No example.');
    const { dialog } = await openOverview();

    const table = await within(dialog).findByRole('table', { name: 'Sections' });
    const row = (await within(table).findByRole('rowheader', { name: /^2\.2/ })).closest('tr')!;
    // Every cell keeps to the row's first line.
    expect(row.className).toContain('align-top');
    const cell = within(row).getAllByRole('cell').at(-1)!;
    const chip = within(cell).getByText('Consistency: duplicated coverage');
    // The chip shares the description's lines and is cut short rather than squeezing the text.
    expect(chip.className).toContain('truncate');
    expect(chip.closest('[data-slot="badge"]')!.className).toContain('max-w-full');
    const text = chip.closest('p')!;
    expect(text.className).toContain('line-clamp-3');
    // The API cuts the description at 280 characters; that whole text stays readable.
    expect(text.title).toHaveLength(280);
    expect(text).toHaveTextContent(text.title);

    const types = within(dialog).getByRole('region', { name: 'Open by type' });
    const consistency = within(types).getByText('Consistency');
    expect(consistency.className).not.toContain('truncate');
    expect(consistency.closest('li')).toHaveTextContent('Consistency1major1minor');
  });

  it("a section's title opens it in the editor", async () => {
    seed('sec-2-2', 'major', 'coverage', 'No example.');
    const { user, dialog, router } = await openOverview();
    await user.click(
      await within(dialog).findByRole('button', {
        name: 'Quantum Byzantine Agreement (QBA) Protocols',
      }),
    );
    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Review' })).toBeNull());
    expect(router.state.location.search).toMatchObject({ node: 'sec-2-2' });
  });

  it('is a palette command too', async () => {
    const user = userEvent.setup();
    renderRouterApp('/p/book-consensus-quantum-2026');
    await screen.findByRole('tree', { name: 'Outline' }, LONG);
    await user.keyboard('{F1}');
    const palette = await screen.findByRole('dialog', { name: 'Commands' }, LONG);
    await user.type(within(palette).getByRole('combobox'), 'review overview');
    await user.keyboard('{Enter}');
    expect(await screen.findByRole('dialog', { name: 'Review' })).toBeInTheDocument();
  });

  it("shows the book's citations by chip status, each with how far it can be trusted (A3b)", async () => {
    seedEvidence(); // one passed, one flagged, one partly supported, one no measured figure
    const { dialog } = await openOverview();
    const stats = await within(dialog).findByRole('heading', { name: 'Citations' }, LONG);
    const card = stats.closest('section')!;
    const stat = (key: string) => card.querySelector(`[data-citation-stat="${key}"] button`)!;
    expect(stat('checked')).toHaveAccessibleName(
      '1, Auto-check passed: 9 in 10 supported on the labelled set',
    );
    expect(stat('partial')).toHaveAccessibleName(
      '1, Auto-check found partial support: 3 in 10 supported on the labelled set',
    );
    expect(stat('flagged')).toHaveAccessibleName(
      '1, Auto-check flagged: none supported on the labelled set',
    );
    expect(stat('unchecked')).toHaveAccessibleName('1, Not auto-checked: no measured figure');
    expect(stat('claims')).toHaveAccessibleName('0, Unsupported claims');
    expect(card).not.toHaveTextContent(/verified/i);
  });

  it('shows no citation card for a book without citations', async () => {
    seed('sec-1-1', 'major', 'grounding', 'The date has no source.');
    const { dialog } = await openOverview();
    await within(dialog).findByRole('heading', { name: 'Open issues' }, LONG);
    expect(within(dialog).queryByRole('heading', { name: 'Citations' })).toBeNull();
  });
});
