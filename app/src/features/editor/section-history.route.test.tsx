import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it } from 'vitest';

import type { SectionVersionDetail } from '@/api/types';
import { sha256Hex } from '@/lib/content-hash';
import { db } from '@/mocks/db';
import { server } from '@/mocks/server';
import { useEditorStore } from '@/stores/editor-store';
import { renderRouterApp } from '@/test/router-test-utils';

// One test per file for routed studio tests that mount the manuscript chunk: see
// `manuscript-sheet-readonly.route.test.tsx`.
const LONG = { timeout: 10000 };

beforeEach(() => useEditorStore.setState({ view: 'write' }));

async function version(
  kind: SectionVersionDetail['kind'],
  text: string,
  authorName: string,
): Promise<SectionVersionDetail> {
  const at = new Date(Date.now() - 3_600_000).toISOString();
  return {
    id: crypto.randomUUID(),
    kind,
    authorId: null,
    authorName,
    runId: null,
    round: null,
    restoredFrom: null,
    createdAt: at,
    updatedAt: at,
    words: text.split(/\s+/).length,
    contentHash: (await sha256Hex(text)) ?? '',
    current: false,
    contentMarkdown: text,
  };
}

describe('Studio editor pane (routed) — the history of a section (#364)', () => {
  it('lists earlier texts with who wrote them, compares one with now and restores it', async () => {
    const user = userEvent.setup();
    const node = db.outlineNodes.get('rl-sec-1-1')!;
    const draft = 'The run wrote this first draft of the section.';
    db.sectionVersions.set(node.id, [
      await version('run', draft, 'Alice Novakova'),
      await version('edit', node.contentMarkdown, 'Karel Dvorak'),
    ]);
    const restores: { expectedContentHash?: string }[] = [];
    server.events.on('request:start', ({ request }) => {
      if (request.method === 'POST' && request.url.endsWith('/restore'))
        void request
          .clone()
          .json()
          .then((body) => restores.push(body as (typeof restores)[number]));
    });
    renderRouterApp('/p/book-reinforcement-learning?node=rl-sec-1-1');
    await waitFor(() => {
      if (!document.querySelector('.md-editor')) throw new Error('the editor is not mounted yet');
    }, LONG);

    await user.click(screen.getByRole('button', { name: 'History' }));
    const dialog = await screen.findByRole('dialog', { name: 'History' }, LONG);
    const list = within(dialog).getByRole('list', { name: 'Versions' });
    expect(await within(list).findByText(/Karel Dvorak/, {}, LONG)).toBeInTheDocument();
    expect(within(list).getByText(/Alice Novakova/)).toBeInTheDocument();
    expect(within(list).getByText(/· now/)).toBeInTheDocument();
    // The earlier version is chosen and compared with the text now.
    const differences = within(dialog).getByRole('region', {
      name: 'Differences from the text now',
    });
    await waitFor(() => expect(differences.querySelector('[data-hunk] ins')).not.toBeNull(), LONG);
    expect(differences.querySelector('[data-hunk] ins')).toHaveTextContent('first draft');

    await user.click(within(dialog).getByRole('button', { name: 'Restore' }));
    await waitFor(() => expect(restores).toHaveLength(1), LONG);
    expect(restores[0]!.expectedContentHash).toBe(await sha256Hex(node.contentMarkdown));
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument(), LONG);
    expect(db.outlineNodes.get(node.id)!.contentMarkdown).toBe(draft);
    await waitFor(
      () =>
        expect(screen.getByRole('textbox', { name: 'Section text' })).toHaveTextContent(
          'first draft',
        ),
      LONG,
    );
    expect(db.sectionVersions.get(node.id)!.at(-1)!.kind).toBe('restore');
  }, 40000);
});
