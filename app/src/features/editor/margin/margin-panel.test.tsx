import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { renderWithProviders } from '@/test/component-test-utils';

import { toServerAnchor } from '@/features/editor/lib/server-anchor';
import type { MarginCardContext } from './card-registry';
import type { MarginGeometry } from './geometry';
import { MarginPanel } from './margin-panel';
import { useMarginStore } from './margin-store';
import { makeComment, makeThread } from './test-helpers';
import { compareThreads, filterThreads } from './threads';

const CTX: MarginCardContext = {
  projectId: 'book-reinforcement-learning',
  nodeId: 'rl-sec-1-1',
  currentUserId: 'user-mock-1',
  restoreEditorFocus: vi.fn(),
  applyServerContent: vi.fn(),
  hasUnsavedEdits: () => false,
  flushEdits: () => Promise.resolve(),
  holdSaving: () => Promise.resolve(() => {}),
  serverAnchor: toServerAnchor,
  editBlockedReason: null,
  revisable: true,
  rewriteBlock: null,
  knownIds: () => new Set<string>(),
};

function geometry(y: Record<string, number>): MarginGeometry {
  const scrollEl = document.createElement('div');
  return {
    scrollEl,
    contentHeight: () => 0,
    setExtraBottom: () => {},
    scrollTop: () => scrollEl.scrollTop,
    scrollBy: (dy) => {
      scrollEl.scrollTop += dy;
    },
    viewportHeight: () => 700,
    measure: (anchors) =>
      new Map(
        anchors
          .filter((anchor) => anchor.id in y)
          .map((a) => [a.id, { y: y[a.id]!, approximate: false }]),
      ),
    reveal: vi.fn(),
    subscribe: () => () => {},
  };
}

const anchored = (id: string, body: string, start: number, extra = {}) =>
  makeThread(
    makeComment({
      id,
      bodyMarkdown: body,
      anchor: { quote: `quote ${id}`, prefix: '', suffix: '', start, end: start + 5 },
      ...extra,
    }),
    { range: { start, end: start + 5 } },
  );

function renderPanel(
  threads: ReturnType<typeof anchored>[],
  y: Record<string, number>,
  extra: Partial<React.ComponentProps<typeof MarginPanel>> = {},
) {
  const state = useMarginStore.getState();
  const visible = filterThreads(threads, state.filter, state.showResolved).sort(compareThreads);
  return renderWithProviders(
    <MarginPanel
      ctx={CTX}
      threads={threads}
      visible={visible}
      loading={false}
      error={false}
      onRetry={vi.fn()}
      composer={null}
      composerRange={null}
      composerQuote=""
      geometry={geometry(y)}
      {...extra}
    />,
  );
}

const tops = () =>
  [...document.querySelectorAll<HTMLElement>('section[data-thread-id]')].map((el) => ({
    id: el.dataset['threadId'],
    top: parseFloat(el.style.top),
  }));

beforeEach(() => useMarginStore.getState().reset());

describe('MarginPanel', () => {
  it('places each card at its anchor and pushes overlapping ones down', async () => {
    renderPanel(
      [anchored('a', 'First', 10), anchored('b', 'Second', 20), anchored('c', 'Far', 20)],
      {
        a: 40,
        b: 60,
        c: 900,
      },
    );
    await waitFor(() => expect(tops()).toHaveLength(3));
    await waitFor(() => {
      const byId = Object.fromEntries(tops().map((t) => [t.id, t.top]));
      expect(byId['a']).toBe(40);
      expect(byId['b']).toBeGreaterThan(40 + 100); // below card a (default height 120 + gap)
      expect(byId['c']).toBe(900);
    });
  });

  describe('focus', () => {
    // a at 200 and b at 210 overlap: b is stacked below a (200 + 120 + 8 = 328). Focusing b snaps it
    // to 210 and pushes a up to 82, which fits above `minTop`, so the snapped layout is used.
    const displaced = () => {
      const g = geometry({ a: 200, b: 210 });
      renderPanel([anchored('a', 'First', 10), anchored('b', 'Second', 20)], {}, { geometry: g });
      return g;
    };
    const card = (id: string) =>
      document.querySelector<HTMLElement>(`section[data-thread-id="${id}"]`)!;
    const topOf = (id: string) => parseFloat(card(id).style.top);

    it('a click on a control inside a displaced card moves neither the card nor the text', async () => {
      const user = userEvent.setup();
      const g = displaced();
      await waitFor(() => expect(topOf('b')).toBe(328));
      await user.click(within(card('b')).getByRole('button', { name: 'Reply' }));
      expect(useMarginStore.getState().focusedId).toBe('b');
      expect(topOf('b')).toBe(328);
      expect(topOf('a')).toBe(200);
      expect(g.scrollEl.scrollTop).toBe(0);
      expect(g.reveal).not.toHaveBeenCalled();
    });

    it('a click on the card itself snaps it to its text but keeps it in place: the text pane scrolls by the displacement', async () => {
      const user = userEvent.setup();
      const g = displaced();
      await waitFor(() => expect(topOf('b')).toBe(328));
      await user.click(card('b'));
      expect(useMarginStore.getState().focusedId).toBe('b');
      await waitFor(() => expect(topOf('b')).toBe(210));
      expect(topOf('a')).toBe(82);
      expect(g.scrollEl.scrollTop).toBe(210 - 328);
      // A control inside the (now snapped) card changes nothing further.
      await user.click(within(card('b')).getByRole('button', { name: 'Reply' }));
      expect(topOf('b')).toBe(210);
      expect(g.scrollEl.scrollTop).toBe(210 - 328);
    });

    it('a reveal request for a card already in view leaves it where it is', async () => {
      const g = displaced();
      await waitFor(() => expect(topOf('b')).toBe(328));
      // jsdom lays nothing out: every box is 0×0 at the origin, i.e. "in view".
      useMarginStore.getState().revealCard('b');
      await waitFor(() => expect(useMarginStore.getState().focusedId).toBe('b'));
      expect(topOf('b')).toBe(328);
      expect(g.scrollEl.scrollTop).toBe(0);
      expect(g.reveal).not.toHaveBeenCalled();
    });
  });

  it('pins section-level and orphaned cards at the top, ahead of anchored ones', async () => {
    const section = makeThread(makeComment({ id: 's', bodyMarkdown: 'About everything' }));
    const orphan = makeThread(
      makeComment({
        id: 'o',
        status: 'orphaned',
        bodyMarkdown: 'Lost',
        anchor: { quote: 'gone words', prefix: '', suffix: '', start: null, end: null },
      }),
    );
    renderPanel([anchored('a', 'Anchored', 3), section, orphan], { a: 30 });
    await waitFor(() => expect(tops()).toHaveLength(3));
    await waitFor(() => {
      const ordered = [...tops()].sort((x, y) => x.top - y.top).map((t) => t.id);
      expect(ordered).toEqual(['s', 'o', 'a']);
    });
    const card = screen.getByRole('region', { name: /\(orphaned\)/ });
    expect(within(card).getByText('Orphaned')).toBeInTheDocument();
    expect(within(card).getByText('gone words')).toBeInTheDocument();
    expect(
      within(screen.getByRole('region', { name: /whole section/ })).getByText('Whole section'),
    ).toBeInTheDocument();
  });

  it('hides resolved threads until asked, and filters by kind', async () => {
    const user = userEvent.setup();
    const resolved = anchored('r', 'Done already', 5, { status: 'resolved' });
    const review = anchored('v', 'Reviewer says no', 8, { kind: 'review' });
    const threads = [anchored('a', 'Open one', 1), resolved, review];
    renderPanel(threads, { a: 10, r: 20, v: 30 });
    expect(screen.queryByText('Done already')).not.toBeInTheDocument();
    // Unsupported kinds are shown read-only rather than dropped.
    expect(screen.getByText('Reviewer says no')).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Show resolved (1)' }));
    expect(useMarginStore.getState().showResolved).toBe(true);
    await user.click(screen.getByRole('radio', { name: 'Comments' }));
    expect(useMarginStore.getState().filter).toBe('comment');
  });

  it('shows the empty state, an error with retry, and the composer for a whole-section comment', async () => {
    const user = userEvent.setup();
    const onRetry = vi.fn();
    const { unmount } = renderPanel([], {}, { error: true, onRetry });
    await user.click(screen.getByRole('button', { name: 'Retry' }));
    expect(onRetry).toHaveBeenCalled();
    unmount();

    renderPanel([], {});
    expect(screen.getByText('No comments')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Comment on the whole section' }));
    expect(useMarginStore.getState().composer).toEqual({ kind: 'comment', anchor: null });
  });

  it('renders the composer card at the selection and cancels with Escape', async () => {
    const user = userEvent.setup();
    useMarginStore.getState().openComposer({
      kind: 'comment',
      anchor: { quote: 'picked', prefix: '', suffix: '', start: 3, end: 9 },
    });
    renderPanel(
      [],
      { draft: 77 },
      {
        composer: useMarginStore.getState().composer,
        composerRange: { start: 3, end: 9 },
        composerQuote: 'picked',
      },
    );
    const box = await screen.findByRole('textbox', { name: 'New comment' });
    expect(box).toHaveFocus();
    expect(screen.getByText('picked')).toBeInTheDocument();
    const card = screen.getByRole('region', { name: 'New comment' });
    await waitFor(() => expect(parseFloat(card.style.top)).toBe(77));
    await user.keyboard('{Escape}');
    expect(useMarginStore.getState().composer).toBeNull();
    expect(CTX.restoreEditorFocus).toHaveBeenCalled();
  });

  describe('review summary strip', () => {
    const summary = {
      okToKeep: false,
      issueCount: 1,
      suggestedEdits: ['Add a proof.'],
      retrievalQueries: [],
      reviewedAt: null,
      revisionRounds: null,
      raisedIssues: null,
      fixedIssues: null,
      textHash: null,
    };

    it('is a fixed header above the card lane, not a card that scrolls away with the text', async () => {
      useMarginStore.getState().setFilter('all');
      renderPanel([anchored('a', 'First', 10)], { a: 20 }, { reviewSummary: summary });
      const strip = await screen.findByRole('region', { name: 'Review summary' });
      const lane = screen.getByRole('region', { name: 'Margin cards' });
      expect(lane.contains(strip)).toBe(false);
      expect(strip.compareDocumentPosition(lane) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
      await waitFor(() => expect(tops().map((t) => t.id)).toEqual(['a']));
    });

    it('shows with All and Review, not with Comments or Suggestions', async () => {
      for (const [filter, shown] of [
        ['all', true],
        ['review', true],
        ['comment', false],
        ['suggestion', false],
      ] as const) {
        useMarginStore.getState().setFilter(filter);
        const view = renderPanel(
          [anchored('a', 'First', 10)],
          { a: 20 },
          { reviewSummary: summary },
        );
        await waitFor(() =>
          expect(!!screen.queryByRole('region', { name: 'Review summary' })).toBe(shown),
        );
        view.unmount();
      }
    });

    it('shows nothing for a section that was never reviewed', () => {
      renderPanel([], {}, { reviewSummary: null });
      expect(screen.queryByRole('region', { name: 'Review summary' })).not.toBeInTheDocument();
    });
  });
});
