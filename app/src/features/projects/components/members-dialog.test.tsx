import userEvent from '@testing-library/user-event';
import { screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';

import { accessFor, db } from '@/mocks/db';
import { MOCK_ACCOUNTS, shareWithMockUser } from '@/mocks/members';
import { ProjectAccessProvider } from '@/features/projects/project-access-provider';
import { useUiStore } from '@/stores/ui-store';
import { renderWithProviders } from '@/test/component-test-utils';

import { MembersDialog } from './members-dialog';

const PROJECT = 'book-consensus-quantum-2026';

afterEach(() => useUiStore.setState({ activeModal: null }));

function renderDialog(role: 'owner' | 'editor' | 'reviewer' | 'reader') {
  useUiStore.setState({ activeModal: 'members' });
  return renderWithProviders(
    <ProjectAccessProvider project={accessFor(role)}>
      <MembersDialog projectId={PROJECT} />
    </ProjectAccessProvider>,
  );
}

describe('MembersDialog (issue #341)', () => {
  it('without invite links, lets the owner add, re-role and remove members, with the refusals inline', async () => {
    db.invitesEnabled = false;
    const user = userEvent.setup();
    renderDialog('owner');
    const people = await screen.findByRole('list', { name: 'People in this project' });
    expect(within(people).getAllByRole('listitem')).toHaveLength(1);
    expect(within(people).getByRole('img', { name: 'Owner' })).toBeInTheDocument();

    await user.type(screen.getByRole('textbox', { name: 'E-mail' }), 'nobody@example.org');
    await user.click(screen.getByRole('button', { name: 'Add member' }));
    expect(await screen.findByRole('alert')).toHaveTextContent(
      'No active account has this e-mail.',
    );

    const grace = MOCK_ACCOUNTS[0]!;
    await user.clear(screen.getByRole('textbox', { name: 'E-mail' }));
    await user.type(screen.getByRole('textbox', { name: 'E-mail' }), grace.email);
    await user.click(screen.getByRole('button', { name: 'Add member' }));
    await waitFor(() => expect(within(people).getAllByRole('listitem')).toHaveLength(2));
    await user.type(screen.getByRole('textbox', { name: 'E-mail' }), grace.email);
    await user.click(screen.getByRole('button', { name: 'Add member' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Already a member.');
    await user.clear(screen.getByRole('textbox', { name: 'E-mail' }));
    expect(screen.getByRole('textbox', { name: 'E-mail' })).toHaveValue('');
    expect(db.members.get(PROJECT)?.[0]).toMatchObject({ userId: grace.userId, role: 'reader' });

    await user.click(screen.getByRole('combobox', { name: `Role of ${grace.displayName}` }));
    await user.click(await screen.findByRole('option', { name: 'Editor' }));
    await waitFor(() => expect(db.members.get(PROJECT)?.[0]?.role).toBe('editor'));

    await user.click(screen.getByRole('button', { name: `Remove ${grace.displayName}` }));
    await user.click(await screen.findByRole('button', { name: 'Remove' }));
    await waitFor(() => expect(within(people).getAllByRole('listitem')).toHaveLength(1));
  });

  it('hands the project over: the member becomes owner, the owner an editor', async () => {
    const user = userEvent.setup();
    const grace = MOCK_ACCOUNTS[0]!;
    db.members.set(PROJECT, [{ ...grace, role: 'editor', isActive: true, addedAt: db.now() }]);
    renderDialog('owner');
    await user.click(
      await screen.findByRole('button', { name: `Make ${grace.displayName} the owner` }),
    );
    await user.click(await screen.findByRole('button', { name: 'Make owner' }));
    await waitFor(() => expect(db.projects.get(PROJECT)?.ownerId).toBe(grace.userId));
    expect(db.members.get(PROJECT)?.map((m) => m.role)).toEqual(['editor']);
  });

  it('shows a member the list read-only, with a way to leave', async () => {
    shareWithMockUser(PROJECT, 'reviewer');
    renderDialog('reviewer');
    const people = await screen.findByRole('list', { name: 'People in this project' });
    expect(within(people).getAllByRole('listitem')).toHaveLength(2);
    expect(screen.queryByRole('textbox', { name: 'E-mail' })).not.toBeInTheDocument();
    expect(screen.queryByRole('combobox')).not.toBeInTheDocument();
    expect(within(people).getByRole('img', { name: 'Reviewer' })).toBeInTheDocument();
    // Leaving navigates away: `members-leave.route.test.tsx`.
    expect(screen.getByRole('button', { name: 'Leave project' })).toBeInTheDocument();
  });

  it('with invite links (issue #348), makes a link once, lists it as pending and revokes it', async () => {
    const user = userEvent.setup();
    renderDialog('owner');
    const people = await screen.findByRole('list', { name: 'People in this project' });
    expect(screen.queryByRole('button', { name: 'Add member' })).not.toBeInTheDocument();

    const address = 'new.colleague.with.a.long.address@faculty.example.org';
    await user.type(screen.getByRole('textbox', { name: 'E-mail' }), address);
    await user.click(screen.getByRole('combobox', { name: 'Role' }));
    await user.click(await screen.findByRole('option', { name: 'Reviewer' }));
    await user.click(screen.getByRole('button', { name: 'Make an invite link' }));

    const link = await screen.findByRole('textbox', { name: `Invite link for ${address}` });
    const token = [...db.links.keys()][0]!;
    expect(link).toHaveValue(`${window.location.origin}/app/join#${token}`);
    expect(db.links.get(token)).toMatchObject({ kind: 'invite', email: address, role: 'reviewer' });
    expect(screen.getByRole('textbox', { name: 'E-mail' })).toHaveValue('');
    await waitFor(() => expect(within(people).getAllByRole('listitem')).toHaveLength(2));
    expect(
      within(people).getByRole('img', { name: 'Invited, not joined yet' }),
    ).toBeInTheDocument();
    expect(within(people).getByRole('img', { name: 'Reviewer' })).toBeInTheDocument();

    await user.click(
      within(people).getByRole('button', { name: `Revoke the invite for ${address}` }),
    );
    await waitFor(() => expect(within(people).getAllByRole('listitem')).toHaveLength(1));
    expect(db.links.size).toBe(0);
    // The link shown for it goes with it.
    expect(
      screen.queryByRole('textbox', { name: `Invite link for ${address}` }),
    ).not.toBeInTheDocument();
  });

  it("refuses an invite for the owner's own address inline", async () => {
    const user = userEvent.setup();
    renderDialog('owner');
    await screen.findByRole('list', { name: 'People in this project' });
    await user.type(screen.getByRole('textbox', { name: 'E-mail' }), 'researcher@autogenbook.dev');
    await user.click(screen.getByRole('button', { name: 'Make an invite link' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('That is the owner.');
  });

  it('says before sending that an invite is outside the admitted domains (issue #355)', async () => {
    db.inviteDomains = [
      { domain: 'muni.cz', subdomains: true },
      { domain: 'mail.muni.cz', subdomains: true },
    ];
    const user = userEvent.setup();
    renderDialog('owner');
    await screen.findByRole('list', { name: 'People in this project' });
    const field = screen.getByRole('textbox', { name: 'E-mail' });
    expect(field).toHaveAttribute('placeholder', 'name@muni.cz');

    await user.type(field, 'someone@evilmuni.cz');
    await user.click(screen.getByRole('button', { name: 'Make an invite link' }));
    expect(await screen.findByRole('alert')).toHaveTextContent(
      'Invites are only for addresses at muni.cz or mail.muni.cz.',
    );
    expect(db.links.size).toBe(0);

    await user.clear(field);
    await user.type(field, 'Someone@FI.muni.cz');
    await user.click(screen.getByRole('button', { name: 'Make an invite link' }));
    expect(
      await screen.findByRole('textbox', { name: 'Invite link for someone@fi.muni.cz' }),
    ).toBeInTheDocument();
  });

  it('says the same when only the API knows the domains changed', async () => {
    const user = userEvent.setup();
    renderDialog('owner');
    await screen.findByRole('list', { name: 'People in this project' });
    db.inviteDomains = [{ domain: 'muni.cz', subdomains: false }];
    await user.type(screen.getByRole('textbox', { name: 'E-mail' }), 'x@example.org');
    await user.click(screen.getByRole('button', { name: 'Make an invite link' }));
    expect(await screen.findByRole('alert')).toHaveTextContent(
      'invites are only for addresses at the admitted domains',
    );
    expect(db.links.size).toBe(0);
  });
});
