import { screen } from '@testing-library/react';
import type { ReactNode } from 'react';
import { describe, expect, it, vi } from 'vitest';

import { accessFor } from '@/mocks/db';
import { MOCK_USER } from '@/mocks/fixtures';
import { ProjectAccessProvider } from '@/features/projects/project-access-provider';
import { renderWithProviders } from '@/test/component-test-utils';

import { MarginCard } from './margin-card';
import type { MarginThread } from './threads';
import { makeComment, makeContext, makeReview, makeSuggestion, makeThread } from './test-helpers';

type Role = 'owner' | 'editor' | 'reviewer' | 'reader';

function renderAs(role: Role, thread: MarginThread, children?: ReactNode) {
  return renderWithProviders(
    <ProjectAccessProvider project={accessFor(role)}>
      <MarginCard
        thread={thread}
        ctx={makeContext({
          currentUserId: MOCK_USER.id,
          onFixWithCopilot: vi.fn(),
          onSendToCopilot: vi.fn(),
          startRevision: vi.fn(),
        })}
        register={() => {}}
        top={0}
        focused={false}
        onFocusCard={vi.fn()}
      />
      {children}
    </ProjectAccessProvider>,
  );
}

function commentThread(authorId: string) {
  const root = makeComment({
    id: `root-${authorId}`,
    authorId,
    authorName: authorId === MOCK_USER.id ? MOCK_USER.displayName : 'Grace Hopper-Lindqvist',
    anchor: { quote: 'the quoted words', prefix: '', suffix: '', start: 4, end: 20 },
  });
  return makeThread(root, { range: { start: 4, end: 20 } });
}

const button = (name: string | RegExp) => screen.queryByRole('button', { name });
const CHANGED = {
  originalMarkdown: 'old words',
  replacementMarkdown: 'new words',
  hunks: [{ start: 0, end: 3, removed: 'old', added: 'new' }],
};

describe('margin cards by role (issue #341)', () => {
  it('a reader reads a thread and can do nothing with it', () => {
    renderAs('reader', commentThread('someone-else'));
    for (const name of ['Reply', 'Resolve', 'Send to Copilot']) expect(button(name)).toBeNull();
  });

  it('a reviewer replies everywhere but resolves only the threads they started', () => {
    const { unmount } = renderAs('reviewer', commentThread('someone-else'));
    expect(button('Reply')).not.toBeNull();
    expect(button('Send to Copilot')).not.toBeNull();
    expect(button('Resolve')).toBeNull();
    unmount();
    renderAs('reviewer', commentThread(MOCK_USER.id));
    expect(button('Resolve')).not.toBeNull();
  });

  it('only who may dismiss reviewer issues dismisses them; a reviewer still asks the copilot to fix one', () => {
    const review = makeThread(makeReview({ id: 'issue-1' }), { range: { start: 4, end: 20 } });
    const { unmount } = renderAs('reviewer', review);
    expect(button('Dismiss')).toBeNull();
    expect(button(/Fix with Copilot/)).not.toBeNull();
    unmount();
    renderAs('editor', review);
    expect(button('Dismiss')).not.toBeNull();
  });

  it('a reviewer withdraws their own suggestion, cannot accept it, and sees no controls on others', () => {
    const own = makeSuggestion(
      { id: 'sug-own', status: 'pending', authorId: MOCK_USER.id },
      CHANGED,
    );
    const { unmount } = renderAs('reviewer', makeThread(own, { range: { start: 4, end: 20 } }));
    expect(button(/^Accept/)).toBeNull();
    expect(button('Withdraw')).not.toBeNull();
    unmount();
    const theirs = makeSuggestion(
      { id: 'sug-theirs', status: 'pending', authorId: 'someone-else' },
      CHANGED,
    );
    const second = renderAs('reviewer', makeThread(theirs, { range: { start: 4, end: 20 } }));
    expect(button(/^Accept/)).toBeNull();
    expect(button('Reject')).toBeNull();
    expect(button('Withdraw')).toBeNull();
    // Trying it again would reject it, which a reviewer may not do to someone else's.
    expect(button(/Try again/)).toBeNull();
    second.unmount();
    renderAs('editor', makeThread(theirs, { range: { start: 4, end: 20 } }));
    expect(button(/^Accept/)).not.toBeNull();
    expect(button('Reject')).not.toBeNull();
  });
});
