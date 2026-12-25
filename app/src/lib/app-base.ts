/**
 * Where the app lives (issue #355): every screen is under `/app` (`/app/login`, `/app/p/...`),
 * leaving `/` to the landing page. This is the one place that names it: Vite's `base`
 * (`vite.config.ts`, the built assets' prefix) is made from it, and the router takes it as its
 * `basepath`, so routes, links and `redirect`/`navigate` targets inside the app never spell it out.
 * nginx (`nginx.conf.template`) serves the build under the same prefix.
 */
export const APP_BASE = '/app';
