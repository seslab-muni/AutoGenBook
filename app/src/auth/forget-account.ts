import type { QueryClient } from '@tanstack/react-query';

import { queryClient as appQueryClient } from '@/app/query-client';
import { useMarginStore } from '@/features/editor/margin/margin-store';
import { useOutlineDraftStore } from '@/stores/outline-draft-store';

/**
 * Drops everything an account left in this browser tab (issue #341): every cached query (its
 * projects and what is in them) and the unsent drafts kept in memory (comments and replies, an
 * outline import). Called on sign-out and before a sign-in, so the next account on this browser
 * sees none of it.
 */
export function forgetAccountState(queryClient: QueryClient = appQueryClient): void {
  queryClient.clear();
  useMarginStore.setState({ drafts: {} });
  useOutlineDraftStore.setState({ drafts: {} });
}
