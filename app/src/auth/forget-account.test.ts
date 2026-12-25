import { QueryClient } from '@tanstack/react-query';
import { describe, expect, it } from 'vitest';

import { useMarginStore } from '@/features/editor/margin/margin-store';
import { EMPTY_DRAFT, useOutlineDraftStore } from '@/stores/outline-draft-store';

import { forgetAccountState } from './forget-account';

describe('forgetAccountState (issue #341)', () => {
  it('drops every cached query and the unsent drafts of the previous account', () => {
    const client = new QueryClient();
    client.setQueryData(['projects', 'detail', 'theirs'], { id: 'theirs' });
    useMarginStore.getState().setDraftText('node-1:reply:t1', 'half a reply');
    useOutlineDraftStore.setState({ drafts: { theirs: { ...EMPTY_DRAFT, open: true } } });

    forgetAccountState(client);

    expect(client.getQueryData(['projects', 'detail', 'theirs'])).toBeUndefined();
    expect(useMarginStore.getState().drafts).toEqual({});
    expect(useOutlineDraftStore.getState().drafts).toEqual({});
  });
});
