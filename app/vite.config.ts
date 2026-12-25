/// <reference types="vitest/config" />
import path from 'node:path';

import tailwindcss from '@tailwindcss/vite';
import { tanstackRouter } from '@tanstack/router-plugin/vite';
import react from '@vitejs/plugin-react';
import { visualizer } from 'rollup-plugin-visualizer';
import { defineConfig } from 'vite';

import { APP_BASE } from './src/lib/app-base.ts';
import { APP_NAME } from './src/lib/app-name.ts';

// https://vite.dev/config/
export default defineConfig({
  // Issue #355: the app lives under /app; `/` is the landing page.
  base: `${APP_BASE}/`,
  plugins: [
    // `%APP_NAME%` in index.html: the product's name lives in src/lib/app-name.ts alone.
    {
      name: 'app-name',
      transformIndexHtml: (html: string) => html.replaceAll('%APP_NAME%', APP_NAME),
    },
    tanstackRouter({
      target: 'react',
      autoCodeSplitting: true,
      routesDirectory: './src/routes',
      generatedRouteTree: './src/routeTree.gen.ts',
      // Route-level tests (e.g. `p.$projectId.runs.$runId.test.tsx`) live alongside their route
      // module rather than off in a mirrored test tree, so exclude test files from route scanning.
      routeFileIgnorePattern: '\\.test\\.[jt]sx?$',
    }),
    react(),
    tailwindcss(),
    // Emits `dist/bundle-stats.json` on every `pnpm build`, consumed by
    // `scripts/check-bundle-budget.mjs` (CI's bundle-budget step, issue #23) - kept
    // unconditional rather than gated behind an env var so the budget check never
    // silently no-ops from a missing report.
    visualizer({
      template: 'raw-data',
      filename: 'dist/bundle-stats.json',
      gzipSize: true,
    }) as import('vite').PluginOption,
  ],
  resolve: {
    alias: {
      '@': path.resolve(import.meta.dirname, './src'),
      // `@uiw/react-codemirror` imports its basic setup statically, which keeps the completion
      // popup and the lint keymap (22 kB gzipped) in the bundle even though the app never uses
      // them. This swaps in the same setup without those two (build, dev and tests alike);
      // `scripts/check-bundle-budget.mjs` fails if they come back. See the file's own comment.
      '@uiw/codemirror-extensions-basic-setup': path.resolve(
        import.meta.dirname,
        './src/features/editor/lib/editor-setup.ts',
      ),
    },
  },
  build: {
    // `scripts/check-bundle-budget.mjs` reads `dist/.vite/manifest.json`'s
    // `isEntry` flag to find the eagerly-loaded entry chunk (as opposed to a
    // route chunk only fetched on navigation) among `dist/bundle-stats.json`'s
    // per-chunk sizes.
    manifest: true,
  },
  server: {
    proxy: {
      '/api': process.env.VITE_API_PROXY_TARGET ?? 'http://localhost:8080',
    },
  },
  test: {
    globals: true,
    environment: 'jsdom',
    setupFiles: ['./src/test/msw-polyfills.ts', './src/test/setup.ts'],
    css: true,
    // Run `@uiw/react-codemirror` through Vite like the app build does, so the `basicSetup` alias above
    // applies in tests too (a dependency left external would use the upstream setup).
    server: { deps: { inline: ['@uiw/react-codemirror'] } },
    exclude: ['node_modules', 'dist', 'e2e'],
    // Above Vitest's own 5000ms default so a busy CI runner has room to actually honor the
    // `asyncUtilTimeout` bump in `src/test/setup.ts` (a test with a couple of sequential async
    // queries, each individually still under that budget, could otherwise still hit Vitest's own
    // per-test wall clock first). A handful of tests with an unusually long real-timer critical
    // path (e.g. `export-dialog.test.tsx`'s "builds a PDF..." test) still set their own higher
    // per-test override where even this isn't enough headroom.
    testTimeout: 15000,
    coverage: {
      provider: 'v8',
      reporter: ['text', 'html', 'lcov'],
      exclude: ['src/routeTree.gen.ts', 'src/components/ui/**'],
    },
  },
});
