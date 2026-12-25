import { useQuery } from '@tanstack/react-query';

import { accessRequests } from '@/api/queries/accounts';
import { auth } from '@/api/queries/auth';

/** How many requests for an account wait (issue #355): for administrators, else 0. */
export function useNewAccessRequests(): number {
  const { data: me } = useQuery(auth.me());
  const admin = me?.isAdmin === true;
  const { data } = useQuery({ ...accessRequests.list(), enabled: admin });
  return admin ? (data?.newCount ?? 0) : 0;
}

/** "Accounts" or "Accounts, 3 new access requests": the entry point's accessible name. */
export function accountsLabel(base: string, count: number): string {
  return count > 0 ? `${base}, ${count} new access request${count === 1 ? '' : 's'}` : base;
}
