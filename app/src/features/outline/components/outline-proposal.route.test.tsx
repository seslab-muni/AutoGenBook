import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { db } from '@/mocks/db';
import { useOutlineDraftStore } from '@/stores/outline-draft-store';
import { useUiStore } from '@/stores/ui-store';
import { renderRouterApp } from '@/test/router-test-utils';

vi.mock('@/api/sse', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/api/sse')>();
  return { ...actual, subscribeRunEvents: vi.fn(() => vi.fn()) };
});

const LONG = { timeout: 10000 };

async function createProject(): Promise<string> {
  const response = await fetch(`${window.location.origin}/api/v1/projects`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'XMLHttpRequest' },
    body: JSON.stringify({ title: 'Statistics', topic: 'Statistics for social scientists' }),
  });
  return ((await response.json()) as { id: string }).id;
}

function nodes(projectId: string) {
  return [...db.outlineNodes.values()].filter((node) => node.projectId === projectId);
}

describe('outline proposals (issue #185)', () => {
  it('a topic-only project gets a proposed outline that fills in, then applies', async () => {
    const projectId = await createProject();
    renderRouterApp(`/p/${projectId}`);
    fireEvent.click(await screen.findByRole('button', { name: 'Propose an outline' }, LONG));
    const draft = await screen.findByRole('list', { name: 'Draft outline' }, LONG);
    expect(await within(draft).findByText('Foundations', undefined, LONG)).toBeInTheDocument();
    expect(await within(draft).findByText('Methods: part 2', undefined, LONG)).toBeInTheDocument();
    await waitFor(() => expect(screen.getByRole('button', { name: /^Apply/ })).toBeEnabled(), LONG);

    fireEvent.click(screen.getByRole('button', { name: /^Apply/ }));
    await waitFor(() => expect(nodes(projectId)).toHaveLength(9), LONG);
    expect([...db.runs.values()].some((run) => run.kind === 'plan')).toBe(true);
  }, 30000);

  it('a person without their own key is told so, with the way to the account settings (issue #481)', async () => {
    db.llmKeyPolicy = 'required';
    const projectId = await createProject();
    renderRouterApp(`/p/${projectId}`);
    fireEvent.click(await screen.findByRole('button', { name: 'Propose an outline' }, LONG));
    expect(
      await screen.findByText(
        'This needs your own LLM API key. Add it in your account settings.',
        undefined,
        LONG,
      ),
    ).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Account settings' }));
    expect(useUiStore.getState().activeModal).toBe('account');
    expect(
      [...db.runs.values()].some((run) => run.kind === 'plan' && run.projectId === projectId),
    ).toBe(false);
    useUiStore.setState({ activeModal: null });
  }, 30000);

  it('a finished proposal survives a reload until it is applied (issue #239)', async () => {
    const projectId = await createProject();
    const first = renderRouterApp(`/p/${projectId}`);
    fireEvent.click(await screen.findByRole('button', { name: 'Propose an outline' }, LONG));
    await waitFor(() => expect(screen.getByRole('button', { name: /^Apply/ })).toBeEnabled(), LONG);

    first.unmount(); // a reload: the tab's drafts are gone, the proposal is on the server
    useOutlineDraftStore.setState({ drafts: {} });
    const second = renderRouterApp(`/p/${projectId}`);
    const draft = await screen.findByRole('list', { name: 'Draft outline' }, LONG);
    expect(await within(draft).findByText('Methods: part 2', undefined, LONG)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /^Apply/ }));
    await waitFor(() => expect(nodes(projectId)).toHaveLength(9), LONG);

    second.unmount();
    useOutlineDraftStore.setState({ drafts: {} });
    renderRouterApp(`/p/${projectId}`);
    expect(await screen.findByText('Methods: part 2', undefined, LONG)).toBeInTheDocument();
    expect(screen.queryByRole('list', { name: 'Draft outline' })).toBeNull();
  }, 30000);

  it('a discarded proposal stays gone after a reload; a running one is followed again', async () => {
    const projectId = await createProject();
    const first = renderRouterApp(`/p/${projectId}`);
    fireEvent.click(await screen.findByRole('button', { name: 'Propose an outline' }, LONG));
    await waitFor(() => expect(screen.getByRole('button', { name: /^Apply/ })).toBeEnabled(), LONG);
    fireEvent.click(screen.getAllByRole('button', { name: /Discard/ })[0]!);
    await waitFor(() => expect(screen.queryByRole('list', { name: 'Draft outline' })).toBeNull());

    first.unmount(); // the outline still differs from the proposal: only the settled mark hides it
    useOutlineDraftStore.setState({ drafts: {} });
    const second = renderRouterApp(`/p/${projectId}`);
    expect(
      await screen.findByRole('button', { name: 'Propose an outline' }, LONG),
    ).toBeInTheDocument();
    await new Promise((resolve) => setTimeout(resolve, 300));
    expect(screen.queryByRole('list', { name: 'Draft outline' })).toBeNull();

    fireEvent.click(screen.getByRole('button', { name: 'Propose an outline' }));
    await screen.findByRole('button', { name: 'Stop the proposal' }, LONG);
    second.unmount(); // reload while it runs
    useOutlineDraftStore.setState({ drafts: {} });
    renderRouterApp(`/p/${projectId}`);
    const draft = await screen.findByRole('list', { name: 'Draft outline' }, LONG);
    expect(await within(draft).findByText('Methods: part 2', undefined, LONG)).toBeInTheDocument();
  }, 30000);

  it("a row's Propose sections fills only that branch", async () => {
    const projectId = await createProject();
    renderRouterApp(`/p/${projectId}`);
    fireEvent.change(await screen.findByRole('textbox', { name: 'Outline' }, LONG), {
      target: { value: '- Descriptive\n- Inference' },
    });
    await screen.findByRole('list', { name: 'Draft outline' }, LONG);
    fireEvent.click(await screen.findByRole('button', { name: /^Apply/ }, LONG));
    await waitFor(() => expect(nodes(projectId)).toHaveLength(2), LONG);

    const row = (await screen.findByText('Inference', undefined, LONG)).closest(
      '[role="treeitem"]',
    ) as HTMLElement;
    fireEvent.contextMenu(row.querySelector('[data-row-line]') as HTMLElement);
    fireEvent.click(await screen.findByRole('menuitem', { name: /^Propose sections/ }));
    const draft = await screen.findByRole('list', { name: 'Draft outline' }, LONG);
    expect(
      await within(draft).findByText('Inference: part 1', undefined, LONG),
    ).toBeInTheDocument();
    await waitFor(() => expect(screen.getByRole('button', { name: /^Apply/ })).toBeEnabled(), LONG);
    fireEvent.click(screen.getByRole('button', { name: /^Apply/ }));
    await waitFor(() => {
      const inference = nodes(projectId).find((node) => node.title === 'Inference');
      expect(nodes(projectId).filter((node) => node.parentId === inference?.id)).toHaveLength(2);
    }, LONG);
  }, 30000);

  it('Stop keeps what the author typed and offers nothing to apply', async () => {
    const projectId = await createProject();
    renderRouterApp(`/p/${projectId}`);
    const composer = await screen.findByRole('textbox', { name: 'Outline' }, LONG);
    fireEvent.change(composer, { target: { value: 'Week 1: Basics' } });
    await screen.findByRole('list', { name: 'Draft outline' }, LONG);
    fireEvent.click(screen.getByRole('button', { name: 'Propose an outline' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Stop the proposal' }, LONG));
    await waitFor(
      () =>
        expect([...db.runs.values()].find((run) => run.kind === 'plan')?.status).toBe('cancelled'),
      LONG,
    );
    await waitFor(
      () => expect(screen.queryByRole('button', { name: 'Stop the proposal' })).toBeNull(),
      LONG,
    );
    expect(screen.getByRole('textbox', { name: 'Outline' })).toHaveValue('Week 1: Basics');
    expect(nodes(projectId)).toHaveLength(0);
  }, 30000);
});
