import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it } from 'vitest';

import { sha256Hex } from '@/lib/content-hash';
import { db } from '@/mocks/db';
import { useEditorStore } from '@/stores/editor-store';
import { renderRouterApp } from '@/test/router-test-utils';

// One test per file for routed studio tests that mount the manuscript chunk: see
// `manuscript-sheet-readonly.route.test.tsx`.
const LONG = { timeout: 10000 };

beforeEach(() => useEditorStore.setState({ view: 'write' }));

describe('Studio editor pane (routed) — citations in the history of a section (#470)', () => {
  it('names a changed citation as the text does, struck through and added, never by its key', async () => {
    const user = userEvent.setup();
    const node = db.outlineNodes.get('rl-sec-1-1')!;
    const source = [...db.sources.values()].find((s) => s.projectId === node.projectId)!;
    const now = `Rewards are discounted over time [kb_${source.kbSourceId}_page_3].`;
    const earlier = `Rewards are discounted over time [kb_${source.kbSourceId}_page_4].`;
    db.outlineNodes.set(node.id, {
      ...node,
      contentMarkdown: now,
      contentHash: (await sha256Hex(now)) ?? '',
    });
    const at = new Date(Date.now() - 3_600_000).toISOString();
    db.sectionVersions.set(node.id, [
      {
        id: crypto.randomUUID(),
        kind: 'edit',
        authorId: null,
        authorName: 'Karel Dvorak',
        runId: null,
        round: null,
        restoredFrom: null,
        createdAt: at,
        updatedAt: at,
        words: 6,
        contentHash: (await sha256Hex(earlier)) ?? '',
        current: false,
        contentMarkdown: earlier,
      },
    ]);
    renderRouterApp('/p/book-reinforcement-learning?node=rl-sec-1-1');
    await waitFor(() => {
      if (!document.querySelector('.md-editor')) throw new Error('the editor is not mounted yet');
    }, LONG);

    await user.click(screen.getByRole('button', { name: 'History' }));
    const dialog = await screen.findByRole('dialog', { name: 'History' }, LONG);
    const differences = within(dialog).getByRole('region', {
      name: 'Differences from the text now',
    });
    await waitFor(() => expect(differences.querySelector('[data-hunk] ins')).not.toBeNull(), LONG);
    const hunk = differences.querySelector('[data-hunk]')!;
    expect(hunk.textContent).not.toContain('kb_');
    // Now: rendered in the project's style, as the Write view shows it. Earlier: a cluster the text
    // no longer has is named by its source and page, as the Write view names one not yet rendered.
    expect(hunk.querySelector('del')).toHaveTextContent(/\[1\]\.$/);
    expect(hunk.querySelector('ins')).toHaveTextContent(`(${source.name}, p. 4)`);
  }, 30000);
});
