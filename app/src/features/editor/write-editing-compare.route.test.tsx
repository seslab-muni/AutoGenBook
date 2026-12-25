import { act, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it } from 'vitest';

import { sha256Hex } from '@/lib/content-hash';
import { editorInternals } from '@/features/editor/wysiwyg/dom-test-utils';
import { posOf, select, type } from '@/features/editor/wysiwyg/test-harness';
import { db } from '@/mocks/db';
import { server } from '@/mocks/server';
import { useEditorStore } from '@/stores/editor-store';
import { renderRouterApp } from '@/test/router-test-utils';

// One test per file for routed studio tests that mount the manuscript chunk: see
// `manuscript-sheet-readonly.route.test.tsx`.
const LONG = { timeout: 10000 };

beforeEach(() => useEditorStore.setState({ view: 'write' }));

describe('Studio editor pane (routed) — comparing a draft with the version saved elsewhere (#364)', () => {
  it('shows what differs, and Keep mine saves the draft over exactly the version it showed', async () => {
    const user = userEvent.setup();
    const patches: { contentMarkdown?: string; expectedContentHash?: string }[] = [];
    server.events.on('request:start', ({ request }) => {
      if (request.method === 'PATCH' && request.url.includes('/outline/'))
        void request
          .clone()
          .json()
          .then((body) => patches.push(body as (typeof patches)[number]));
    });
    const { queryClient } = renderRouterApp('/p/book-reinforcement-learning?node=rl-sec-1-1');
    await waitFor(() => {
      if (!document.querySelector('.md-editor')) throw new Error('the editor is not mounted yet');
    }, LONG);

    const { view } = editorInternals();
    act(() => {
      select(view, posOf(view, 'Because'));
      type(view, 'MINE ');
    });
    const node = db.outlineNodes.get('rl-sec-1-1')!;
    const theirs = `THEIRS\n\n${node.contentMarkdown}`;
    db.outlineNodes.set(node.id, {
      ...node,
      contentMarkdown: theirs,
      updatedAt: new Date(Date.now() + 60_000).toISOString(),
    });
    await act(async () => {
      await queryClient.invalidateQueries();
    });

    const notice = (
      await screen.findByText(/This section was changed elsewhere/, {}, LONG)
    ).closest('[role="status"]') as HTMLElement;
    // Keeping mine is only offered next to what it would overwrite.
    expect(within(notice).queryByRole('button', { name: 'Keep mine' })).not.toBeInTheDocument();
    await user.click(within(notice).getByRole('button', { name: 'Compare' }));

    const dialog = await screen.findByRole('dialog', { name: 'Changed elsewhere' });
    const differences = within(dialog).getByRole('region', { name: 'Differences' });
    await waitFor(() => expect(differences.querySelector('del')).not.toBeNull(), LONG);
    expect(differences.querySelector('del')).toHaveTextContent('THEIRS');
    expect(differences.querySelector('ins')).toHaveTextContent('MINE Because');
    expect(patches).toHaveLength(0);

    await user.click(within(dialog).getByRole('button', { name: 'Keep mine' }));
    await waitFor(() => expect(patches).toHaveLength(1), LONG);
    expect(patches[0]!.contentMarkdown).toContain('MINE Because');
    expect(patches[0]!.contentMarkdown).not.toContain('THEIRS');
    expect(patches[0]!.expectedContentHash).toBe(await sha256Hex(theirs));
    expect(screen.queryByText(/This section was changed elsewhere/)).not.toBeInTheDocument();
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  }, 40000);
});
