import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';

import { db } from '@/mocks/db';
import { useUiStore } from '@/stores/ui-store';
import { renderRouterApp } from '@/test/router-test-utils';

const PROJECT = 'book-consensus-quantum-2026';
const LONG = { timeout: 10000 };

function switchOn(): void {
  const project = db.projects.get(PROJECT)!;
  db.projects.set(PROJECT, { ...project, chapterDigests: true });
}

describe('chapter summaries and key terms (issue #449)', () => {
  it('drafts a chapter digest, edits it, follows a term to its section and lists the glossary', async () => {
    switchOn();
    const user = userEvent.setup();
    const { router } = renderRouterApp(`/p/${PROJECT}`);
    const tree = await screen.findByRole('tree', { name: 'Outline' }, LONG);
    const [badge] = await within(tree).findAllByRole(
      'button',
      { name: 'Summary and key terms: none yet' },
      LONG,
    );
    await user.click(badge!);
    const view = await screen.findByTestId('digest-view', {}, LONG);
    await user.click(within(view).getByRole('button', { name: 'Draft' }));
    expect(await within(view).findByDisplayValue(/in two sentences/, {}, LONG)).toBeInTheDocument();
    expect(
      within(view).getByRole('img', { name: 'Drafted by the system from this chapter' }),
    ).toBeInTheDocument();
    // A term's section: its number in the picker, number and title in its name (a cut title at
    // 1000 px read "1.1 Arc").
    const picker = within(view).getByRole('combobox', { name: /^Section of term 1: 1\.1 \S/ });
    expect(picker).toHaveTextContent(/^1\.1$/);

    // A person's edit is saved as it is typed; the state says it is theirs.
    const summary = within(view).getByRole('textbox', { name: 'Summary' });
    await user.type(summary, ' Edited.');
    await waitFor(() => expect(db.digests.get('ch-1')?.origin).toBe('person'), LONG);
    expect(db.digests.get('ch-1')?.summary).toMatch(/Edited\.$/);
    expect(await within(view).findByRole('img', { name: /^Edited by/ }, LONG)).toBeInTheDocument();

    // The glossary lists the term; its pointer opens the section it points to.
    await user.click(screen.getByRole('button', { name: 'Glossary' }));
    const glossary = await screen.findByTestId('glossary-view', {}, LONG);
    const [entry] = await within(glossary).findAllByTestId('glossary-entry', {}, LONG);
    await user.click(within(entry!).getByRole('button', { name: /^Open section 1\.1 / }));
    await waitFor(
      () => expect(router.state.location.search).toMatchObject({ node: 'sec-1-1' }),
      LONG,
    );
  }, 30000);

  it('tells a person without their own key, once, and opens the account settings', async () => {
    switchOn();
    db.llmKeyPolicy = 'required';
    const user = userEvent.setup();
    renderRouterApp(`/p/${PROJECT}`);
    const tree = await screen.findByRole('tree', { name: 'Outline' }, LONG);
    const [badge] = await within(tree).findAllByRole(
      'button',
      { name: 'Summary and key terms: none yet' },
      LONG,
    );
    await user.click(badge!);
    const view = await screen.findByTestId('digest-view', {}, LONG);
    await user.click(within(view).getByRole('button', { name: 'Draft' }));
    expect(
      await screen.findByText(
        'This needs your own LLM API key. Add it in your account settings.',
        {},
        LONG,
      ),
    ).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Account settings' }));
    expect(await screen.findByRole('heading', { name: 'Account' }, LONG)).toBeInTheDocument();
    expect([...db.runs.values()].some((run) => run.kind === 'digest')).toBe(false);
    useUiStore.setState({ activeModal: null });
  }, 30000);

  it('shows a reader the digest without anything that changes it, and conflicts in the glossary', async () => {
    switchOn();
    db.setRole(PROJECT, 'reader');
    const now = new Date().toISOString();
    const base = {
      origin: 'system' as const,
      drafted: true,
      stale: true,
      checks: { stats: {} },
      updatedAt: now,
    };
    db.digests.set('ch-1', {
      ...base,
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
      contentHash: 'h1',
    });
    db.digests.set('ch-2', {
      ...base,
      stale: false,
      nodeId: 'ch-2',
      summary: 'Signatures help.',
      terms: [
        {
          term: 'Quorum',
          definition: 'Two thirds of the replicas.',
          nodeId: null,
          support: 'supported',
        },
      ],
      contentHash: 'h2',
    });
    const user = userEvent.setup();
    renderRouterApp(`/p/${PROJECT}?digest=ch-1`);
    const view = await screen.findByTestId('digest-view', {}, LONG);
    expect(
      await within(view).findByText('Agreement needs a loyal majority.', {}, LONG),
    ).toBeInTheDocument();
    expect(within(view).queryByRole('textbox')).not.toBeInTheDocument();
    expect(within(view).queryByRole('button', { name: /Draft/ })).not.toBeInTheDocument();
    expect(
      within(view).getByRole('img', { name: 'The chapter changed since this was drafted' }),
    ).toBeInTheDocument();
    expect(within(view).getByRole('button', { name: /^Open section 1\.1 / })).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Glossary' }));
    const glossary = await screen.findByTestId('glossary-view', {}, LONG);
    expect(
      await within(glossary).findByRole(
        'img',
        { name: 'Chapters define this term differently' },
        LONG,
      ),
    ).toBeInTheDocument();
  }, 30000);

  it('shows nothing of it while the setting is off', async () => {
    const project = db.projects.get(PROJECT)!;
    db.projects.set(PROJECT, { ...project, chapterDigests: false });
    renderRouterApp(`/p/${PROJECT}?digest=ch-1`);
    const tree = await screen.findByRole('tree', { name: 'Outline' }, LONG);
    expect(
      within(tree).queryByRole('button', { name: /Summary and key terms/ }),
    ).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Glossary' })).not.toBeInTheDocument();
    expect(screen.queryByTestId('digest-view')).not.toBeInTheDocument();
  }, 30000);

  it('is on for a project that does not say (the API default) and marks only chapters with text (issue #484)', async () => {
    const project = db.projects.get(PROJECT)!;
    const unset = { ...project };
    delete unset.chapterDigests;
    db.projects.set(PROJECT, unset);
    const empty = () => {
      for (const [id, node] of db.outlineNodes)
        if (node.projectId === PROJECT) db.outlineNodes.set(id, { ...node, contentMarkdown: '' });
    };
    empty();
    const { unmount } = renderRouterApp(`/p/${PROJECT}`);
    const tree = await screen.findByRole('tree', { name: 'Outline' }, LONG);
    // No text yet: no digest icon and no glossary.
    expect(
      within(tree).queryByRole('button', { name: /Summary and key terms/ }),
    ).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Glossary' })).not.toBeInTheDocument();
    unmount();

    // A section of chapter 1 gets text: chapter 1 alone shows its empty digest, and the glossary.
    const section = db.outlineNodes.get('sec-1-1')!;
    db.outlineNodes.set('sec-1-1', { ...section, contentMarkdown: 'Some text.' });
    renderRouterApp(`/p/${PROJECT}`);
    const again = await screen.findByRole('tree', { name: 'Outline' }, LONG);
    const badges = await within(again).findAllByRole(
      'button',
      { name: 'Summary and key terms: none yet' },
      LONG,
    );
    expect(badges).toHaveLength(1);
    expect(badges[0]!.closest('[role="treeitem"]')).toHaveAttribute('data-node-id', 'ch-1');
    expect(screen.getByRole('button', { name: 'Glossary' })).toBeInTheDocument();
  }, 30000);
});
