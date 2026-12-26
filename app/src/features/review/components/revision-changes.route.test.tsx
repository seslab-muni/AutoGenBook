import { act, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type { ReviewRound } from '@/api/types';
import { getCommands } from '@/features/commands/registry';
import { db } from '@/mocks/db';
import { seedReviewCard } from '@/mocks/fixtures';
import { useEditorStore } from '@/stores/editor-store';
import { useUiStore } from '@/stores/ui-store';
import { sha256Hex } from '@/lib/content-hash';
import { renderRouterApp } from '@/test/router-test-utils';

const LONG = { timeout: 10000 };
const NODE = 'sec-1-1';

beforeEach(() => {
  useEditorStore.setState({ view: 'write' });
  useUiStore.setState({ marginOpen: true, rightOverlayOpen: false, activeModal: null });
});

/** A section the engine revised once: issue 1 fixed, issue 2 still open (with its card). */
async function seedRevised({ editedSince = false } = {}) {
  const node = db.outlineNodes.get(NODE)!;
  const after = node.contentMarkdown;
  const before = `Unsupported claim. ${after}`;
  seedReviewCard(
    node,
    { type: 'grounding', severity: 'major', description: 'No source.', requiredFix: 'Cite it.' },
    null,
  );
  const card = [...db.comments.values()].find((c) => c.kind === 'review' && c.nodeId === NODE)!;
  const hash = await sha256Hex(editedSince ? 'another text' : after);
  db.outlineNodes.set(NODE, {
    ...node,
    reviewSummary: {
      okToKeep: false,
      issueCount: 1,
      suggestedEdits: [],
      retrievalQueries: [],
      reviewedAt: '2026-12-24T10:00:00Z',
      revisionRounds: 1,
      raisedIssues: 2,
      fixedIssues: 1,
      textHash: hash,
    },
  });
  const issue = (number: number, outcome: 'fixed' | 'open', description: string) => ({
    number,
    type: number === 1 ? 'grounding' : 'grounding',
    severity: 'major' as const,
    description,
    requiredFix: 'Fix it.',
    quote: '',
    start: number === 1 ? 0 : null,
    end: number === 1 ? 18 : null,
    outcome,
    note: outcome === 'open' ? 'The claim still has no source.' : '',
    openStart: null,
    openEnd: null,
    commentId: outcome === 'open' ? card.id : null,
    commentStatus: null,
  });
  const round: ReviewRound = {
    round: 1,
    runId: null,
    summary: 'Dropped the claim.',
    before,
    after,
    hunks: [{ start: 0, end: 19, removed: 'Unsupported claim. ', added: '' }],
    issues: [issue(1, 'fixed', 'An unsupported claim.'), issue(2, 'open', 'No source.')],
    newIssues: [],
    kept: true,
  };
  db.reviewRounds.set(NODE, [round]);
  return card;
}

const TITLE = /^1\.1 Formal Safety and Liveness Definitions$/;

async function openSection() {
  const user = userEvent.setup();
  const app = renderRouterApp(`/p/book-consensus-quantum-2026?node=${NODE}`);
  const write = await screen.findByRole('radio', { name: 'Write' }, LONG);
  const views = write.parentElement as HTMLElement;
  return { user, views, ...app };
}

/** Opens the dialog from the section's review strip; returns it and the strip's button. */
async function openFromStrip(user: ReturnType<typeof userEvent.setup>) {
  const strip = await screen.findByRole('region', { name: 'Review summary' }, LONG);
  const opener = within(strip).getByRole('button', { name: 'What the review changed' });
  await user.click(opener);
  const dialog = await screen.findByRole('dialog', { name: TITLE }, LONG);
  return { dialog, opener };
}

describe('what the review changed (issues #310, #321)', () => {
  it('shows a round the engine undid as undone, its issues still actionable (#319)', async () => {
    const card = await seedRevised();
    const [round] = db.reviewRounds.get(NODE)!;
    db.reviewRounds.set(NODE, [
      {
        ...round!,
        kept: false,
        issues: round!.issues.map((issue) => ({ ...issue, commentId: card.id })),
      },
      { ...round!, round: 2 },
    ]);
    const { user } = await openSection();
    const { dialog } = await openFromStrip(user);
    const panel = await within(dialog).findByRole(
      'complementary',
      {
        name: 'What the revision addressed',
      },
      LONG,
    );
    expect(within(panel).getByRole('button', { name: 'Round 1, undone' })).toHaveAttribute(
      'aria-pressed',
      'true',
    );
    expect(panel.querySelector('[data-undone]')).toHaveTextContent('Undone');
    // "Fixed" in the discarded text only: the issue keeps its card's actions.
    const [fixedInAttempt] = within(panel).getAllByRole('listitem');
    expect(fixedInAttempt).toHaveTextContent('Fixed');
    expect(within(fixedInAttempt!).getByRole('button', { name: 'Dismiss' })).toBeInTheDocument();

    await user.click(within(panel).getByRole('button', { name: 'Round 2' }));
    expect(panel.querySelector('[data-undone]')).toBeNull();
  });

  it('tells a removed citation apart from a fix, with its open card (#363)', async () => {
    const card = await seedRevised();
    const [round] = db.reviewRounds.get(NODE)!;
    db.reviewRounds.set(NODE, [
      {
        ...round!,
        issues: [
          {
            ...round!.issues[0]!,
            type: 'unsupported_citation',
            outcome: 'citation_removed',
            note: 'The citation was removed and nothing cited instead.',
            commentId: card.id,
            commentStatus: 'open',
          },
        ],
      },
    ]);
    const { user } = await openSection();
    const { dialog } = await openFromStrip(user);
    const panel = await within(dialog).findByRole(
      'complementary',
      { name: 'What the revision addressed' },
      LONG,
    );
    const [removed] = within(panel).getAllByRole('listitem');
    expect(removed!.querySelector('[data-outcome="citation_removed"]')).toHaveTextContent(
      'Citation removed',
    );
    expect(removed).not.toHaveTextContent('Fixed');
    expect(removed).toHaveTextContent('The citation was removed and nothing cited instead.');
    expect(within(removed!).getByRole('button', { name: 'Dismiss' })).toBeInTheDocument();
  });

  it('shows a repaired citation as re-cited or rewritten, resolved, with what happened (A2b)', async () => {
    await seedRevised();
    const [round] = db.reviewRounds.get(NODE)!;
    const base = round!.issues[0]!;
    db.reviewRounds.set(NODE, [
      {
        ...round!,
        issues: [
          {
            ...base,
            type: 'unsupported_citation',
            outcome: 'recited',
            note: 'Cited lamport.pdf instead: the check found its excerpt states the sentence.',
            repair: { before: 'A [kb_a].', after: 'A [kb_b].', newKey: 'kb_b' },
          },
          {
            ...base,
            number: 2,
            type: 'unsupported_citation',
            outcome: 'rewritten',
            note: 'Rewritten to what the cited excerpt states.',
          },
        ],
      },
    ]);
    const { user } = await openSection();
    const { dialog } = await openFromStrip(user);
    const panel = await within(dialog).findByRole(
      'complementary',
      { name: 'What the revision addressed' },
      LONG,
    );
    const [recited, rewritten] = within(panel).getAllByRole('listitem');
    expect(recited!.querySelector('[data-outcome="recited"]')).toHaveTextContent('Re-cited');
    expect(recited).toHaveTextContent('Cited lamport.pdf instead');
    // What the repair changed, before and after.
    const change = recited!.querySelector('[data-repair]')!;
    expect(change.querySelector('del')).toHaveTextContent('A [kb_a].');
    expect(change.querySelector('ins')).toHaveTextContent('A [kb_b].');
    expect(rewritten!.querySelector('[data-outcome="rewritten"]')).toHaveTextContent(
      'Rewritten to the source',
    );
    // Resolved: neither offers its card's actions, and they look like a fix, not a warning.
    for (const item of [recited!, rewritten!]) {
      expect(within(item).queryByRole('button', { name: 'Dismiss' })).toBeNull();
      expect(item.querySelector('[data-outcome]')!.className).toContain('border-success');
    }
  });

  it('marks a single undone round without a round switch', async () => {
    await seedRevised();
    const [round] = db.reviewRounds.get(NODE)!;
    db.reviewRounds.set(NODE, [{ ...round!, kept: false }]);
    const { user } = await openSection();
    const { dialog } = await openFromStrip(user);
    const panel = await within(dialog).findByRole(
      'complementary',
      { name: 'What the revision addressed' },
      LONG,
    );
    expect(within(panel).queryByRole('group', { name: 'Round' })).toBeNull();
    expect(panel.querySelector('[data-undone]')).toHaveAttribute(
      'title',
      'The section kept its text from before this round',
    );
  });

  it('is a dialog over the studio: the diff, numbers in place, the outcomes beside', async () => {
    const card = await seedRevised();
    // Opened over the Source view: it never changes the editor's view.
    useEditorStore.setState({ view: 'source' });
    const { user, views } = await openSection();
    // Not a view of the editor: its switch stays Write | Source.
    expect(
      within(views)
        .getAllByRole('radio')
        .map((r) => r.textContent),
    ).toEqual(['Write', 'Source']);
    const { dialog, opener } = await openFromStrip(user);
    expect(dialog).toHaveAccessibleDescription('What the review changed');

    const text = await within(dialog).findByRole('article', {}, LONG);
    expect(text.querySelector('del')).toHaveTextContent('Removed: Unsupported claim.');
    // Its number in the text leads to the issue (its jump), and marks its change.
    await user.click(within(text).getByRole('button', { name: 'Issue 1, fixed' }));
    expect(
      within(dialog).getByRole('button', { name: /^Show in the text: An unsupported/ }),
    ).toHaveFocus();
    expect(text.querySelector('del')).toHaveAttribute('data-active');

    const panel = within(dialog).getByRole('complementary', {
      name: 'What the revision addressed',
    });
    expect(panel).toHaveTextContent('2 raised');
    expect(panel).toHaveTextContent('1 fixed');
    expect(panel).toHaveTextContent('1 open');
    expect(panel).toHaveTextContent('−2 words');
    expect(panel.querySelector('[data-edited-since]')).toBeNull();
    const items = within(panel).getAllByRole('listitem');
    expect(items[0]).toHaveTextContent('Fixed');
    expect(within(items[0]!).queryByRole('button', { name: 'Dismiss' })).toBeNull();
    expect(items[1]).toHaveTextContent('Still open');

    // A still-open issue keeps its card's Dismiss.
    await user.click(within(items[1]!).getByRole('button', { name: 'Dismiss' }));
    await waitFor(() => expect(db.comments.get(card.id)?.status).toBe('resolved'));
    expect(await within(panel).findByText('Dismissed')).toBeInTheDocument();

    // Escape closes it, and the focus goes back to what opened it.
    await user.keyboard('{Escape}');
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    await waitFor(() => expect(opener).toHaveFocus());
    expect(within(views).getByRole('radio', { name: 'Source' })).toHaveAttribute(
      'aria-checked',
      'true',
    );
  }, 20000);

  it('an issue brings its change into view and marks it, by pointer and by keyboard', async () => {
    await seedRevised();
    const { user } = await openSection();
    const { dialog } = await openFromStrip(user);
    const text = await within(dialog).findByRole('article', {}, LONG);
    const scrolled: Element[] = [];
    const scroll = vi.spyOn(Element.prototype, 'scrollIntoView').mockImplementation(function (
      this: Element,
    ) {
      scrolled.push(this);
    });
    try {
      const jump = within(dialog).getByRole('button', {
        name: /^Show in the text: An unsupported/,
      });
      expect(text.querySelector('[data-active]')).toBeNull();
      await user.click(jump);
      expect(jump).toHaveAttribute('aria-current', 'true');
      const removed = text.querySelector('del')!;
      expect(removed).toHaveAttribute('data-active');
      const marker = text.querySelector<HTMLElement>('[data-marker="1"]')!;
      expect(marker).toHaveAttribute('data-active');
      expect(scrolled).toContain(removed);
      // The focus goes to its number at the change (which leads back to the issue).
      expect(marker).toHaveFocus();

      // Again from the keyboard: the change comes into view once more.
      scrolled.length = 0;
      jump.focus();
      await user.keyboard('{Enter}');
      expect(scrolled).toContain(removed);
    } finally {
      scroll.mockRestore();
    }

    // A whole-section issue has no place in the text: it offers no jump.
    const panel = within(dialog).getByRole('complementary', {
      name: 'What the revision addressed',
    });
    const whole = within(panel).getAllByRole('listitem')[1]!;
    expect(within(whole).queryByRole('button', { name: /^Show in the text/ })).toBeNull();
  }, 20000);

  it('Fix with Copilot closes the dialog onto the text, the issue in the margin', async () => {
    const card = await seedRevised();
    const { user } = await openSection();
    const { dialog } = await openFromStrip(user);
    const panel = await within(dialog).findByRole(
      'complementary',
      { name: 'What the revision addressed' },
      LONG,
    );
    await user.click(within(panel).getByRole('button', { name: 'Fix with Copilot' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    await waitFor(() =>
      expect(
        [...db.comments.values()].some((c) => c.kind === 'suggestion' && c.nodeId === NODE),
      ).toBe(true),
    );
    // The focus is on the issue's card, where the suggestion comes in.
    await waitFor(() =>
      expect(document.activeElement?.closest(`[data-thread-id="${card.id}"]`)).not.toBeNull(),
    );
  }, 20000);

  it('opens from the Fixed cell of the review overview, over that section', async () => {
    await seedRevised();
    const user = userEvent.setup();
    const { router } = renderRouterApp('/p/book-consensus-quantum-2026');
    await screen.findByRole('tree', { name: 'Outline' }, LONG);
    await user.click(screen.getByRole('button', { name: 'Review overview' }));
    const overview = await screen.findByRole('dialog', { name: 'Review' });
    await user.click(
      await within(overview).findByRole(
        'button',
        { name: /fixed, what the review changed in 1\.1 Formal Safety/ },
        LONG,
      ),
    );
    const dialog = await screen.findByRole('dialog', { name: TITLE }, LONG);
    expect(await within(dialog).findByRole('article', {}, LONG)).toBeInTheDocument();
    // The request is dropped from the address: Back or a reload does not open it again.
    await waitFor(() => expect(router.state.location.search).toEqual({ node: NODE }));
    // Its opener went with the overview: closing it leaves the focus in the text.
    await user.keyboard('{Escape}');
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    await waitFor(() =>
      expect(
        screen.getByRole('region', { name: 'Manuscript' }).contains(document.activeElement),
      ).toBe(true),
    );
  }, 20000);

  it('opens from the palette for the open section', async () => {
    await seedRevised();
    await openSection();
    await screen.findByRole('region', { name: 'Review summary' }, LONG);
    const command = getCommands().find((c) => c.id === 'editor.changes')!;
    expect(command.disabledReason).toBeUndefined();
    act(() => command.run!());
    expect(await screen.findByRole('dialog', { name: TITLE }, LONG)).toBeInTheDocument();
  }, 20000);

  it('says so when the text was edited since the revision', async () => {
    await seedRevised({ editedSince: true });
    const { user } = await openSection();
    const { dialog } = await openFromStrip(user);
    expect(
      await within(dialog).findByText('Edited since this revision', {}, LONG),
    ).toBeInTheDocument();
  }, 20000);

  it('switches between two rounds, and says so when the rounds are gone', async () => {
    await seedRevised();
    const [first] = db.reviewRounds.get(NODE)!;
    db.reviewRounds.set(NODE, [
      first!,
      { ...first!, round: 2, before: first!.after, hunks: [], issues: [first!.issues[1]!] },
    ]);
    const { user } = await openSection();
    const { dialog } = await openFromStrip(user);
    const rounds = await within(dialog).findByRole('group', { name: 'Round' }, LONG);
    // A mark of round 1 does not follow to round 2.
    await user.click(
      within(dialog).getByRole('button', { name: /^Show in the text: An unsupported/ }),
    );
    expect(within(dialog).getByRole('article').querySelector('[data-active]')).not.toBeNull();
    expect(within(rounds).getByRole('button', { name: 'Round 1' })).toHaveAttribute(
      'aria-pressed',
      'true',
    );
    await user.click(within(rounds).getByRole('button', { name: 'Round 2' }));
    const panel = within(dialog).getByRole('complementary', {
      name: 'What the revision addressed',
    });
    expect(panel).toHaveTextContent('1 raised');
    expect(within(dialog).getByRole('article').querySelector('del')).toBeNull();
  }, 20000);

  it('says so when the rounds the review names are not there', async () => {
    await seedRevised();
    db.reviewRounds.set(NODE, []);
    const { user } = await openSection();
    const { dialog } = await openFromStrip(user);
    expect(
      await within(dialog).findByText('No revision of this section was kept.', {}, LONG),
    ).toBeInTheDocument();
  }, 20000);

  it('drops a request to open it on a section without rounds, and opens nothing', async () => {
    const { router } = renderRouterApp(
      `/p/book-consensus-quantum-2026?node=${NODE}&review=changes`,
    );
    await screen.findByRole('radio', { name: 'Write' }, LONG);
    await waitFor(() => expect(router.state.location.search).toEqual({ node: NODE }));
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('offers nothing for a section without rounds', async () => {
    await openSection();
    await waitFor(() =>
      expect(getCommands().find((c) => c.id === 'editor.changes')?.disabledReason).toBe(
        'The review did not revise this section.',
      ),
    );
    expect(screen.queryByRole('button', { name: 'What the review changed' })).toBeNull();
  });
});
