import userEvent from '@testing-library/user-event';
import { screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import type { Notification } from '@/api/types';
import { db } from '@/mocks/db';
import { FIGURES_PROJECT_ID } from '@/mocks/fixtures';
import { renderRouterApp } from '@/test/router-test-utils';

function line(over: Partial<Notification> & Pick<Notification, 'kind'>): Notification {
  return {
    id: crypto.randomUUID(),
    createdAt: '2026-12-25T10:00:00Z',
    read: false,
    count: 1,
    ...over,
  };
}

function firstNode(): { id: string; title: string } {
  const node = [...db.outlineNodes.values()].find((n) => n.projectId === FIGURES_PROJECT_ID);
  if (!node) throw new Error('the seed has no section');
  return node;
}

describe('notifications (issue #383)', () => {
  it('counts, lists, marks read and unread, and agrees with the Accounts count', async () => {
    db.isAdmin = true;
    db.accessRequests = [
      {
        id: crypto.randomUUID(),
        email: 'jana@muni.cz',
        displayName: 'Jana Nováková-Šťastná',
        note: null,
        status: 'new',
        createdAt: '2026-12-25T12:00:00Z',
      },
    ];
    const node = firstNode();
    db.notifications = [
      line({
        kind: 'comment_reply',
        createdAt: '2026-12-25T11:00:00Z',
        projectId: FIGURES_PROJECT_ID,
        projectTitle: 'Konsenzus v kvantových sítích',
        nodeId: node.id,
        nodeTitle: node.title,
        actorName: 'Jiří Dvořák',
        excerpt: 'Tady chybí citace na Lamporta.',
        count: 3,
      }),
      line({
        kind: 'member_removed',
        createdAt: '2026-12-24T09:00:00Z',
        projectTitle: 'Starý projekt',
      }),
      line({
        kind: 'run_succeeded',
        createdAt: '2026-12-23T09:00:00Z',
        read: true,
        projectId: FIGURES_PROJECT_ID,
        projectTitle: 'Konsenzus v kvantových sítích',
        runKind: 'export',
      }),
    ];
    const user = userEvent.setup();
    renderRouterApp('/');

    const bell = await screen.findByRole('button', { name: 'Notifications, 3 unread' });
    expect(
      await screen.findByRole('link', { name: 'Accounts, 1 new access request' }),
    ).toBeInTheDocument();

    await user.click(bell);
    const panel = await screen.findByRole('dialog', { name: 'Notifications' });
    const rows = within(panel).getAllByRole('listitem');
    expect(rows).toHaveLength(4);
    expect(rows[0]).toHaveTextContent('Access request, unread: Jana Nováková-Šťastná');
    // A request leaves when decided, not when read: no control to mark it.
    expect(within(rows[0]!).queryByRole('button', { name: /Mark/ })).not.toBeInTheDocument();
    expect(rows[1]).toHaveTextContent(`Reply, unread: ${node.title}`);
    expect(rows[1]).toHaveTextContent('Jiří Dvořák · Konsenzus v kvantových sítích');
    expect(rows[1]).toHaveTextContent('(3 times)');
    expect(rows[1]).toHaveTextContent('Tady chybí citace na Lamporta.');
    // Removed: the title it had, and no way into the project.
    expect(rows[2]).toHaveTextContent('Removed from the project, unread: Starý projekt');
    expect(within(rows[2]!).queryAllByRole('button')).toHaveLength(1);
    expect(rows[3]).toHaveTextContent('Run finished (Export):');

    await user.click(within(rows[2]!).getByRole('button', { name: 'Mark read' }));
    await screen.findByRole('button', { name: 'Notifications, 2 unread' });
    await user.click(within(rows[3]!).getByRole('button', { name: 'Mark unread' }));
    await screen.findByRole('button', { name: 'Notifications, 3 unread' });

    await user.click(within(panel).getByRole('button', { name: 'Mark all read' }));
    // The access request stays unread, and both numbers say so.
    await screen.findByRole('button', { name: 'Notifications, 1 unread' });
    expect(
      screen.getByRole('link', { name: 'Accounts, 1 new access request' }),
    ).toBeInTheDocument();
    expect(db.notifications.every((n) => n.read)).toBe(true);
  });

  it('opens the section a comment is on and marks it read', async () => {
    const node = firstNode();
    const id = crypto.randomUUID();
    db.notifications = [
      line({
        id,
        kind: 'section_comment',
        projectId: FIGURES_PROJECT_ID,
        projectTitle: 'Konsenzus',
        nodeId: node.id,
        nodeTitle: node.title,
        actorName: 'Recenzent Čížek',
      }),
    ];
    const user = userEvent.setup();
    const { router } = renderRouterApp('/');
    await user.click(await screen.findByRole('button', { name: 'Notifications, 1 unread' }));
    const panel = await screen.findByRole('dialog', { name: 'Notifications' });
    const name = `Comment, unread: ${node.title} Recenzent Čížek · Konsenzus · `;
    await user.click(
      within(panel).getByRole('button', { name: (value) => value.startsWith(name) }),
    );
    await waitFor(() => expect(router.state.location.pathname).toBe(`/p/${FIGURES_PROJECT_ID}`));
    expect(router.state.location.search).toEqual({ node: node.id });
    await waitFor(() => expect(db.notifications[0]!.read).toBe(true));
    expect(screen.queryByRole('dialog', { name: 'Notifications' })).not.toBeInTheDocument();
  });

  it('is quiet with nothing to say', async () => {
    const user = userEvent.setup();
    renderRouterApp('/');
    await user.click(await screen.findByRole('button', { name: 'Notifications' }));
    expect(await screen.findByText('Nothing yet')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Mark all read' })).toBeDisabled();
  });
});
