import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it } from 'vitest';

import type { ReviewRound } from '@/api/types';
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
  };
  db.reviewRounds.set(NODE, [round]);
  return card;
}

async function openSection() {
  const user = userEvent.setup();
  renderRouterApp(`/p/book-consensus-quantum-2026?node=${NODE}`);
  const write = await screen.findByRole('radio', { name: 'Write' }, LONG);
  const views = write.parentElement as HTMLElement;
  return { user, views };
}

describe('what the review changed (issue #310)', () => {
  it('shows the text before against the revised text, numbers in place, the outcomes beside', async () => {
    const card = await seedRevised();
    const { user, views } = await openSection();
    await user.click(within(views).getByRole('radio', { name: 'Changes' }));

    const text = await screen.findByRole('article', {}, LONG);
    expect(text.querySelector('del')).toHaveTextContent('Removed: Unsupported claim.');
    // Its number in the text leads to the issue.
    await user.click(within(text).getByRole('button', { name: 'Issue 1, fixed' }));
    expect(document.getElementById('round-issue-1')).toHaveFocus();

    const panel = screen.getByRole('complementary', { name: 'What the revision addressed' });
    expect(panel).toHaveTextContent('2 raised');
    expect(panel).toHaveTextContent('1 fixed');
    expect(panel).toHaveTextContent('1 open');
    expect(panel).toHaveTextContent('−2 words');
    expect(panel.querySelector('[data-edited-since]')).toBeNull();
    const items = within(panel).getAllByRole('listitem');
    expect(items[0]).toHaveTextContent('Fixed');
    expect(within(items[0]!).queryByRole('button')).toBeNull();
    expect(items[1]).toHaveTextContent('Still open');

    // A still-open issue keeps its card's Dismiss.
    await user.click(within(items[1]!).getByRole('button', { name: 'Dismiss' }));
    await waitFor(() => expect(db.comments.get(card.id)?.status).toBe('resolved'));
    expect(await within(panel).findByText('Dismissed')).toBeInTheDocument();

    // Back to the text.
    await user.click(within(views).getByRole('radio', { name: 'Write' }));
    expect(screen.queryByRole('article')).toBeNull();
  }, 20000);

  it('says so when the text was edited since the revision', async () => {
    await seedRevised({ editedSince: true });
    const { user, views } = await openSection();
    await user.click(within(views).getByRole('radio', { name: 'Changes' }));
    expect(await screen.findByText('Edited since this revision', {}, LONG)).toBeInTheDocument();
  }, 20000);

  it('switches between two rounds, and says so when the rounds are gone', async () => {
    await seedRevised();
    const [first] = db.reviewRounds.get(NODE)!;
    db.reviewRounds.set(NODE, [
      first!,
      { ...first!, round: 2, before: first!.after, hunks: [], issues: [first!.issues[1]!] },
    ]);
    const { user, views } = await openSection();
    await user.click(within(views).getByRole('radio', { name: 'Changes' }));
    const rounds = await screen.findByRole('group', { name: 'Round' }, LONG);
    expect(within(rounds).getByRole('button', { name: 'Round 1' })).toHaveAttribute(
      'aria-pressed',
      'true',
    );
    await user.click(within(rounds).getByRole('button', { name: 'Round 2' }));
    const panel = screen.getByRole('complementary', { name: 'What the revision addressed' });
    expect(panel).toHaveTextContent('1 raised');
    expect(screen.getByRole('article').querySelector('del')).toBeNull();
  }, 20000);

  it('says so when the rounds the review names are not there', async () => {
    await seedRevised();
    db.reviewRounds.set(NODE, []);
    const { user, views } = await openSection();
    await user.click(within(views).getByRole('radio', { name: 'Changes' }));
    expect(
      await screen.findByText('No revision of this section was kept.', {}, LONG),
    ).toBeInTheDocument();
  }, 20000);

  it('offers no Changes for a section without rounds', async () => {
    const { views } = await openSection();
    expect(
      within(views)
        .getAllByRole('radio')
        .map((r) => r.textContent),
    ).toEqual(['Write', 'Source']);
  });
});
