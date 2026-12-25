import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it } from 'vitest';

import type { SectionVersionDetail } from '@/api/types';
import { sha256Hex } from '@/lib/content-hash';
import { db } from '@/mocks/db';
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

describe('Studio editor pane (routed) — restoring over a text changed elsewhere (#364)', () => {
  it('is refused, says so in the dialog, and changes nothing', async () => {
    const user = userEvent.setup();
    const node = db.outlineNodes.get('rl-sec-1-1')!;
    db.sectionVersions.set(node.id, [
      await version('run', 'An earlier text of the section.', 'Alice Novakova'),
      await version('edit', node.contentMarkdown, 'Karel Dvorak'),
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
    await waitFor(() => expect(differences.querySelector('[data-hunk]')).not.toBeNull(), LONG);

    // Someone saves meanwhile; this tab has not seen it.
    const theirs = `${node.contentMarkdown}\n\nSaved by someone else.`;
    db.outlineNodes.set(node.id, { ...db.outlineNodes.get(node.id)!, contentMarkdown: theirs });
    await user.click(within(dialog).getByRole('button', { name: 'Restore' }));
    expect(await within(dialog).findByRole('alert', {}, LONG)).toHaveTextContent(/changed/i);
    expect(db.outlineNodes.get(node.id)!.contentMarkdown).toBe(theirs);
    expect(db.sectionVersions.get(node.id)!.at(-1)!.kind).toBe('edit');
  }, 40000);
});
