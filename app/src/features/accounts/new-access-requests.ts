import { useQuery } from '@tanstack/react-query';

import { auth } from '@/api/queries/auth';
import { notifications } from '@/api/queries/notifications';

/** How many requests for an account wait (issue #355): for administrators, else 0. The same poll
 * as the bell's count, which includes them (issue #383), so the two never disagree. */
export function useNewAccessRequests(): number {
  const { data: me } = useQuery(auth.me());
  const { data } = useQuery({ ...notifications.unread(), enabled: me !== undefined });
  return me?.isAdmin === true ? (data?.accessRequests ?? 0) : 0;
}

/** "Accounts" or "Accounts, 3 new access requests": the entry point's accessible name. */
export function accountsLabel(base: string, count: number): string {
  return count > 0 ? `${base}, ${count} new access request${count === 1 ? '' : 's'}` : base;
}
