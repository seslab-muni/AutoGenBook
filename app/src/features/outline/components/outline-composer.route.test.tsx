import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { db } from '@/mocks/db';
import { renderRouterApp } from '@/test/router-test-utils';

vi.mock('@/api/sse', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/api/sse')>();
  return { ...actual, subscribeRunEvents: vi.fn(() => vi.fn()) };
});

const LONG = { timeout: 8000 };

async function createProject(): Promise<string> {
  const response = await fetch(`${window.location.origin}/api/v1/projects`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'XMLHttpRequest' },
    body: JSON.stringify({ title: 'Služby', topic: 'Úvod do vědy o službách' }),
  });
  return ((await response.json()) as { id: string }).id;
}

function nodes(projectId: string) {
  return [...db.outlineNodes.values()].filter((node) => node.projectId === projectId);
}

describe('outline composer (issue #185)', () => {
  it('an empty project opens on the composer; pasted text becomes a draft and Apply writes it', async () => {
    const projectId = await createProject();
    renderRouterApp(`/p/${projectId}`);
    const composer = await screen.findByRole('textbox', { name: 'Outline' }, LONG);
    expect(await screen.findByRole('button', { name: /^[a-z]{2} / }, LONG)).toBeInTheDocument();

    fireEvent.change(composer, { target: { value: '1. Foundations\n  1.1 Services\n2. Value' } });
    const draft = await screen.findByRole('list', { name: 'Draft outline' }, LONG);
    expect(within(draft).getByText('Services')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: /^Apply/ }));
    await waitFor(() => expect(nodes(projectId)).toHaveLength(3), LONG);
    const services = nodes(projectId).find((node) => node.title === 'Services');
    expect(nodes(projectId).find((node) => node.id === services?.parentId)?.title).toBe(
      'Foundations',
    );
    // The project now has an outline: the composer gives way to the editor, the draft is gone.
    await waitFor(
      () => expect(screen.queryByRole('list', { name: 'Draft outline' })).toBeNull(),
      LONG,
    );
    expect(await screen.findByRole('tree', { name: 'Outline' }, LONG)).toBeInTheDocument();
  }, 20000);

  it('an import into an existing outline shows removed sections and keeps them when merging', async () => {
    const projectId = await createProject();
    renderRouterApp(`/p/${projectId}`);
    const composer = await screen.findByRole('textbox', { name: 'Outline' }, LONG);
    fireEvent.change(composer, { target: { value: '- Keep\n- Old' } });
    await screen.findByRole('list', { name: 'Draft outline' }, LONG);
    fireEvent.click(screen.getByRole('button', { name: /^Apply/ }));
    await waitFor(() => expect(nodes(projectId)).toHaveLength(2), LONG);
    const old = nodes(projectId).find((node) => node.title === 'Old');
    if (old) db.outlineNodes.set(old.id, { ...old, contentMarkdown: 'Written text.' });

    fireEvent.click(await screen.findByRole('button', { name: 'Import' }, LONG));
    fireEvent.change(await screen.findByRole('textbox', { name: 'Outline' }, LONG), {
      target: { value: '- Keep\n- New' },
    });
    const draft = await screen.findByRole('list', { name: 'Draft outline' }, LONG);
    expect(within(draft).getByText('Old').closest('li')).toHaveAttribute(
      'data-draft-state',
      'removed',
    );
    // A removed section holds text: merging (it stays) is the default.
    expect(screen.getByRole('button', { name: 'Keep removed sections' })).toHaveAttribute(
      'aria-pressed',
      'true',
    );

    fireEvent.click(screen.getByRole('button', { name: /^Apply/ }));
    await waitFor(
      () =>
        expect(
          nodes(projectId)
            .map((node) => node.title)
            .sort(),
        ).toEqual(['Keep', 'New', 'Old']),
      LONG,
    );
    expect(nodes(projectId).find((node) => node.title === 'Old')?.contentMarkdown).toBe(
      'Written text.',
    );
  }, 20000);
});
