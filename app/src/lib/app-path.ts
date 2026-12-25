import { APP_BASE } from './app-base';

/** `/app/p/1` -> `/p/1`: the address bar's path as the router names it. */
export function routerPath(pathname: string = window.location.pathname): string {
  if (pathname === APP_BASE) return '/';
  return pathname.startsWith(`${APP_BASE}/`) ? pathname.slice(APP_BASE.length) : pathname;
}

/** An absolute URL of an app screen, for a link handed to someone else. */
export function appUrl(path: string): string {
  return `${window.location.origin}${APP_BASE}${path}`;
}
