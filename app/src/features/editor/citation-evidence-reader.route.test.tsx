import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';

import {
  EVIDENCE_NODE,
  EVIDENCE_PROJECT,
  seedEvidence,
} from '@/features/editor/__fixtures__/citation-evidence';
import { db } from '@/mocks/db';
import { renderRouterApp } from '@/test/router-test-utils';

// One test per file: it mounts the manuscript chunk.
const LONG = { timeout: 10000 };

describe('the passage and check behind each citation, for a reader (issue #367)', () => {
  it('shows the statuses in the read-only view and opens the whole excerpt', async () => {
    const { k1, k2 } = seedEvidence();
    db.setRole(EVIDENCE_PROJECT, 'reader');
    const user = userEvent.setup();
    renderRouterApp(`/p/${EVIDENCE_PROJECT}?node=${EVIDENCE_NODE}`);

    const chips = async (key: string) => screen.findAllByTestId(`citation-chip-${key}`, {}, LONG);
    await waitFor(async () => {
      const [checked, handAdded] = await chips(k1);
      expect(checked).toHaveAttribute('data-cite-status', 'checked');
      expect(handAdded).toHaveAttribute('data-cite-status', 'unchecked');
      expect((await chips(k2))[0]).toHaveAttribute('data-cite-status', 'flagged');
    }, LONG);
    expect(document.querySelector('.md-editor')).toBeNull();
    const [checked] = await chips(k1);
    expect(checked!.tagName).toBe('BUTTON'); // a reader reaches it with the keyboard too
    // Its name: the citation as it reads and the check's status, never the key; it pins a card, a
    // non-modal dialog (issue #485).
    expect(checked).toHaveAccessibleName(/^\S.*, Auto-check passed$/);
    expect(checked).toHaveAttribute('aria-haspopup', 'dialog');
    const [flaggedChip, partlyChip] = await chips(k2);
    expect(flaggedChip).toHaveAccessibleName(/, Auto-check flagged$/);
    expect(partlyChip).toHaveAccessibleName(/, Auto-check found partial support$/);
    expect(partlyChip).toHaveAttribute('data-cite-status', 'partial');
    const [, handAddedChip] = await chips(k1);
    expect(handAddedChip).toHaveAccessibleName(/, Not auto-checked$/);
    // Told apart by icon, never colour alone; the colours rank them: passed neutral, partly
    // supported amber, flagged red.
    const icons = [checked!, partlyChip!, flaggedChip!, handAddedChip!].map((chip) =>
      chip.querySelector('svg')?.getAttribute('class'),
    );
    expect(new Set(icons).size).toBe(4);
    expect(partlyChip!.className).toContain('bg-warning/15');
    expect(flaggedChip!.className).toContain('bg-destructive/12');
    expect(checked!.className).not.toMatch(/warning|destructive/);
    for (const chip of [checked!, flaggedChip!, partlyChip!, handAddedChip!]) {
      expect(chip.getAttribute('aria-label') ?? chip.textContent).not.toContain('kb_');
    }

    await user.click(checked!);
    const card = await screen.findByRole('dialog', {}, LONG);
    expect(card).toHaveAttribute('data-citation-card', 'pinned');
    expect(within(card).getByText('Auto-check passed')).toBeInTheDocument();
    expect(card).toHaveTextContent('Generálové se musí shodnout');
    expect(card).toHaveTextContent('Konec.'); // the whole excerpt, not a snippet
    expect(card).toHaveTextContent('p. 3');
    await waitFor(() => expect(card).toHaveFocus(), LONG);
    await user.keyboard('{Escape}');
    await waitFor(() => expect(document.querySelector('[data-citation-card]')).toBeNull(), LONG);
    await waitFor(() => expect(checked).toHaveFocus(), LONG);
    partlyChip!.focus();
    await user.keyboard('{Enter}');
    const partial = await screen.findByRole('dialog', {}, LONG);
    expect(within(partial).getByText('Auto-check found partial support')).toBeInTheDocument();
    // One surface: the card and nothing else over the text.
    expect(document.querySelectorAll('[data-citation-card], [role="tooltip"]')).toHaveLength(1);
  }, 30000);
});
