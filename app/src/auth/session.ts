import { apiClient, unwrap } from '@/api/client';
import { forgetAccountState } from '@/auth/forget-account';

/**
 * The signed-in user. There is no synchronous "do we have a session" check — the session cookie
 * is httpOnly, so `GET /auth/me` (via `auth.me()` in `@/api/queries/auth`, driven through
 * `requireAuth`'s `beforeLoad`) is the only way to learn whether one exists.
 */
export interface Session {
  userId: string;
  email: string;
  displayName: string;
}

/**
 * Headers every mutating `apiClient`/`uploadFile` request needs. The session itself travels as
 * an httpOnly cookie the browser attaches automatically (same-origin, `SameSite=Lax`) — this is
 * only the CSRF header the backend requires on every non-GET/HEAD/OPTIONS `/api/v1` request.
 */
export function getAuthHeaders(): Record<string, string> {
  return { 'X-Requested-With': 'XMLHttpRequest' };
}

/**
 * Logs the current session out: calls `POST /auth/logout` (best-effort — the cookie is cleared
 * either way once this navigates to `/login`), navigates to `/login`, then empties the whole
 * query cache - the account's projects and everything in them included (issue #341), so the next
 * account on this browser never sees them. Not a hook (called from a plain click handler in `AppHeader`'s user menu), so it
 * drives the API call directly rather than through `useLogoutMutation`.
 *
 * `router` is imported dynamically (see `@/api/client`'s `responseMiddleware` for why): a static
 * import here would put `@/app/router` in the same circular chain as this module and
 * `@/api/client`, risking it capturing an uninitialized `queryClient` depending on bundler
 * evaluation order. Navigation happens before the cache removal for the same reason it does
 * there: `AppHeader`'s `useQuery(auth.me())` is still a mounted, active observer at this point,
 * and removing its query while it's still observed would trigger an immediate (and pointless)
 * refetch — navigating away first unmounts that observer.
 */
export function signOut(redirect?: string): void {
  void unwrap(apiClient.POST('/api/v1/auth/logout'))
    .catch(() => {
      // Best-effort: even if the request fails (e.g. already logged out elsewhere), the local
      // session cache is cleared and the user is sent to /login regardless.
    })
    .finally(() => {
      void import('@/app/router')
        .then(({ router }) =>
          router.navigate({ to: '/login', search: redirect ? { redirect } : {} }),
        )
        .then(() => forgetAccountState());
    });
}
