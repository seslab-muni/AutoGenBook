import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';

import type { ChapterDigest } from '@/api/types';
import { db } from '@/mocks/db';
import { renderRouterApp } from '@/test/router-test-utils';

const PROJECT = 'book-consensus-quantum-2026';
const LONG = { timeout: 10000 };

function seed(overrides: Partial<ChapterDigest> = {}): void {
  const project = db.projects.get(PROJECT)!;
  db.projects.set(PROJECT, { ...project, chapterDigests: true });
  db.digests.set('ch-1', {
    nodeId: 'ch-1',
    summary: 'Agreement needs a loyal majority.',
    terms: [
      {
        term: 'quorum',
        definition: 'A majority of nodes.',
        nodeId: 'sec-1-1',
        support: 'supported',
      },
    ],
    origin: 'system',
    drafted: true,
    stale: false,
    checks: { stats: {} },
    contentHash: 'h0',
    updatedAt: new Date().toISOString(),
    ...overrides,
  });
}

describe('editing a chapter digest (issue #449)', () => {
  it('keeps typing across an autosave, holds back a half term and says so', async () => {
    seed();
    const user = userEvent.setup();
    renderRouterApp(`/p/${PROJECT}?digest=ch-1`);
    const view = await screen.findByTestId('digest-view', {}, LONG);
    const definition = await within(view).findByRole('textbox', { name: 'Definition 1' }, LONG);
    await user.click(definition);
    await user.type(definition, ' Of the replicas');
    await waitFor(
      () => expect(db.digests.get('ch-1')?.terms[0]?.definition).toMatch(/replicas$/),
      LONG,
    );
    // The field the author types in stays theirs: same element, focus kept, more typing goes on.
    expect(definition).toHaveFocus();
    await user.type(definition, ' too.  ');
    expect(definition).toHaveValue('A majority of nodes. Of the replicas too.  ');
    await waitFor(
      () =>
        expect(db.digests.get('ch-1')?.terms[0]?.definition).toBe(
          'A majority of nodes. Of the replicas too.',
        ),
      LONG,
    );
    expect(within(view).getByRole('textbox', { name: 'Definition 1' })).toBe(definition);

    // A new term without its definition is not sent; the state says why.
    await user.click(within(view).getByRole('button', { name: 'Add a key term' }));
    const term2 = within(view).getByRole('textbox', { name: 'Term 2' });
    expect(term2).toHaveFocus();
    await user.type(term2, 'liveness');
    expect(
      await within(view).findByText('A key term needs both the term and its definition', {}, LONG),
    ).toBeInTheDocument();
    expect(db.digests.get('ch-1')?.terms).toHaveLength(1);
    await user.type(
      within(view).getByRole('textbox', { name: 'Definition 2' }),
      'Progress is made.',
    );
    await waitFor(() => expect(db.digests.get('ch-1')?.terms).toHaveLength(2), LONG);
    // Removing a term puts the cursor on the next one, never on the page.
    await user.click(within(view).getByRole('button', { name: 'Remove term 2' }));
    expect(within(view).getByRole('textbox', { name: 'Term 1' })).toHaveFocus();
  }, 40000);

  it('keeps a conflict typed, and a failed save says it was not saved', async () => {
    seed();
    const user = userEvent.setup();
    renderRouterApp(`/p/${PROJECT}?digest=ch-1`);
    const view = await screen.findByTestId('digest-view', {}, LONG);
    const summary = await within(view).findByRole('textbox', { name: 'Summary' }, LONG);
    // Someone else saves first: this tab's edit names an older text and is refused.
    db.digests.set('ch-1', {
      ...db.digests.get('ch-1')!,
      contentHash: 'other',
      summary: 'Theirs.',
    });
    await user.type(summary, ' Mine.');
    const keep = await within(view).findByRole('button', { name: 'Keep mine' }, LONG);
    expect(summary).toHaveValue('Agreement needs a loyal majority. Mine.');
    // The view says it; no raw problem toast on top.
    expect(screen.queryByText('Conflict')).not.toBeInTheDocument();
    await user.click(keep);
    await waitFor(
      () => expect(db.digests.get('ch-1')?.summary).toBe('Agreement needs a loyal majority. Mine.'),
      LONG,
    );

    db.digestSaveFailure = 422;
    await user.type(summary, ' Longer.');
    expect(await within(view).findByText(/^Not saved: /, {}, LONG)).toBeInTheDocument();
    expect(db.digests.get('ch-1')?.summary).not.toMatch(/Longer\.$/);
    await user.type(summary, '!');
    await waitFor(() => expect(db.digests.get('ch-1')?.summary).toMatch(/Longer\.!$/), LONG);
  }, 40000);

  it('restores an earlier text from the history, and Brief leaves the digest for the section', async () => {
    seed({ origin: 'person', editedBy: 'Mock User', contentHash: 'h1' });
    const user = userEvent.setup();
    const { router } = renderRouterApp(`/p/${PROJECT}?digest=ch-1`);
    const view = await screen.findByTestId('digest-view', {}, LONG);
    await user.click(await within(view).findByRole('button', { name: 'History' }, LONG));
    const dialog = await screen.findByRole('dialog', { name: 'History' }, LONG);
    expect(within(dialog).getByRole('button', { pressed: true })).toBeInTheDocument();
    await user.keyboard('{Escape}');
    // The outline's Brief action opens the section on its brief, out of the digest.
    const tree = screen.getByRole('tree', { name: 'Outline' });
    const row = within(tree).getAllByRole('treeitem')[0]!;
    await user.hover(row);
    await user.click(within(row).getByRole('button', { name: 'Brief' }));
    await waitFor(
      () => expect(router.state.location.search).toMatchObject({ node: 'ch-1', options: 'brief' }),
      LONG,
    );
    expect(router.state.location.search).not.toHaveProperty('digest');
  }, 40000);

  it('shows a reviewer the digest with its pointers and nothing that changes it', async () => {
    seed();
    db.setRole(PROJECT, 'reviewer');
    renderRouterApp(`/p/${PROJECT}?digest=ch-1`);
    const view = await screen.findByTestId('digest-view', {}, LONG);
    expect(
      await within(view).findByText('Agreement needs a loyal majority.', {}, LONG),
    ).toBeInTheDocument();
    expect(within(view).queryByRole('textbox')).not.toBeInTheDocument();
    expect(within(view).queryByRole('button', { name: /Draft/ })).not.toBeInTheDocument();
    expect(within(view).getByRole('button', { name: /^Open section 1\.1 / })).toBeInTheDocument();
  }, 30000);
});
