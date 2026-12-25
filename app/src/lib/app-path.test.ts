import { describe, expect, it } from 'vitest';

import { APP_BASE } from './app-base';
import { appUrl, routerPath } from './app-path';

describe('app paths (issue #355)', () => {
  it('lives under /app', () => expect(APP_BASE).toBe('/app'));

  it('names the address bar path as the router does', () => {
    expect(routerPath('/app/p/1/runs/2')).toBe('/p/1/runs/2');
    expect(routerPath('/app/')).toBe('/');
    expect(routerPath('/app')).toBe('/');
    expect(routerPath('/application')).toBe('/application');
    expect(routerPath('/login')).toBe('/login');
  });

  it('builds an absolute link to a screen', () => {
    expect(appUrl('/join')).toBe(`${window.location.origin}/app/join`);
  });
});
