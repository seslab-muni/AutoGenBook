#!/usr/bin/env node
// Enforces the bundle-size budgets from issue #23: the eagerly loaded JS (the entry chunk plus
// every chunk it imports statically, which the browser fetches before first render) must stay
// under 320 kB gzipped (336 kB until issue #459), and the whole JS+CSS bundle (every chunk `rollup-plugin-visualizer`
// reports — lazy route chunks included, static assets like fonts excluded, since those are
// never bundled through Rollup) under 1152 kB gzipped (1 MB until the editable Write view, issue
// #182 phase 5, added its editor as one lazily loaded chunk: 1012.9 kB before; the review fixes
// (verification in context, the link popover, the clipboard guard) grew it, and the ceiling is the
// measured total rounded up to the next 16 kB). The dependency refresh (issue #186) raised both to
// the measured size rounded up to the next 16 kB: React 19.3's react-dom adds 16 kB, lucide-react
// 3.5 kB; the eager budget was 300 kB on the entry chunk alone, which Vite 8.2 split into 13 eager
// chunks (312.5 kB together) and Vite 8.4 emits as one. The outline composer, its draft view and
// the language menu (issue #185) took the total to 1186.8 kB in CI: 1200 kB. The sources' record
// state icons and the lazily loaded bibliographic record editor (issue #175) took it to 1200.6 kB:
// 1216 kB. Figures (issue #187: the gallery, the picker, the Write view's figure element and its
// caption editor) took it to 1234.5 kB: 1248 kB. The accounts screen, the /join page and the
// invite flow (issue #348, both pages lazily loaded) took it to 1249.5 kB: 1264 kB. The save-conflict
// comparison and the section history (issue #364, the history dialog lazily loaded) took it to
// 1264.4 kB in CI: 1280 kB. The notification bell (issue #383) and the reference-library import
// with its "no file yet" list (issue #375) took it to 1281.9 kB: 1296 kB; the citation check on
// demand (issue #390: the header button, its palette commands) adds about 1.5 kB. Chapter summaries,
// key terms and the glossary (issue #449: their two views, lazily loaded, the history dialog, the
// outline's chapter icons) took it to 1300.0 kB: 1312 kB. Text alternatives of figures (issue #459)
// came with loading every dialog that only a click opens (settings, sources, run, account, members,
// export, record, figures, review overview, run history) when it first opens: the studio's first
// load (the third budget: the entry, the two studio route chunks and their static imports, each
// file gzipped whole) fell from 328.1 kB before the chapter summaries to 272.9 kB, while the total
// is 1312.1 kB (chunk overhead): the total budget is that rounded up to the next 8 kB, 1320 kB,
// the eager one is lowered to 320 kB (312.3 kB measured), the studio's set to 288 kB. The export
// dialog's alt-text warning (issue #480, its words in the lazily loaded dialog) took the total to
// 1320.8 kB in CI: 1328 kB. All are overridable
// via env vars so the numbers can be retuned without touching this file (the issue itself says
// "adjust after the first measurement"). The formatting toolbar (issue #487: the toolbar, the Source
// view's formatting commands, the Write view's formulas and tables, Radix Toolbar; all in the lazily
// loaded editor chunks, the eager and studio loads unchanged) took the total to 1341.4 kB: 1352 kB
// (the next 8 kB and one more, since CI measures a little above a local build).
//
// Reads two files `pnpm build` produces (see `vite.config.ts`):
//   - dist/.vite/manifest.json  — Vite's manifest; `index.html`'s entry names the entry chunk file.
//   - dist/bundle-stats.json    — rollup-plugin-visualizer's `raw-data` report: a `tree` of chunk
//     nodes down to per-module leaves, and a `nodeParts` map from leaf `uid` to
//     `{renderedLength, gzipLength}`. A chunk's total gzip size is the sum of its leaves' sizes
//     (gzip doesn't distribute linearly over concatenation, so this is an approximation — always
//     an overestimate relative to the real, single-stream gzip of the whole chunk file, which
//     keeps the check conservative rather than blind to growth).

import { readFile, readdir } from 'node:fs/promises';
import path from 'node:path';
import { gzipSync } from 'node:zlib';

const DIST_DIR = path.resolve(import.meta.dirname, '../dist');
const EAGER_BUDGET_BYTES = Number(process.env.BUNDLE_EAGER_BUDGET_KB ?? 320) * 1024;
const TOTAL_BUDGET_BYTES = Number(process.env.BUNDLE_TOTAL_BUDGET_KB ?? 1352) * 1024;
const STUDIO_BUDGET_BYTES = Number(process.env.BUNDLE_STUDIO_BUDGET_KB ?? 288) * 1024;
// The studio's two route components (TanStack Router splits each route file by export).
const STUDIO_ROUTES = /^src\/routes\/p\.\$projectId(\.index)?\.tsx\?tsr-split=component$/;

/**
 * What opening a project's studio (/p/:id) fetches before the first click: the entry, the studio's
 * two route chunks and every chunk they import statically, CSS included - each file gzipped whole.
 */
async function studioFirstLoad(manifest) {
  const routes = Object.keys(manifest).filter((key) => STUDIO_ROUTES.test(key));
  const roots = [...Object.keys(manifest).filter((key) => manifest[key].isEntry), ...routes];
  const seen = new Set();
  const files = new Set();
  const walk = (key) => {
    if (seen.has(key) || !manifest[key]) return;
    seen.add(key);
    files.add(manifest[key].file);
    for (const css of manifest[key].css ?? []) files.add(css);
    for (const target of manifest[key].imports ?? []) walk(target);
  };
  roots.forEach(walk);
  let bytes = 0;
  for (const file of files) bytes += gzipSync(await readFile(path.join(DIST_DIR, file))).length;
  return { bytes, routes: routes.length };
}

function sumLeafGzip(node, nodeParts) {
  if (node.uid !== undefined) {
    return nodeParts[node.uid]?.gzipLength ?? 0;
  }
  return (node.children ?? []).reduce((total, child) => total + sumLeafGzip(child, nodeParts), 0);
}

/** Every module the visualizer reports, across all chunks, as its full path (parent names joined). */
function moduleNames(node, parents = [], out = []) {
  const here = [...parents, node.name ?? ''];
  if (node.uid !== undefined) out.push(here.join('/'));
  for (const child of node.children ?? []) moduleNames(child, here, out);
  return out;
}

/**
 * Modules that must not be in the bundle: the editor's setup is a trimmed copy
 * (`src/features/editor/lib/editor-setup.ts`, aliased over `@uiw/codemirror-extensions-basic-setup` in
 * `vite.config.ts`) so the completion popup and the lint keymap stay out. If the alias stops applying
 * (a rename upstream, a config change), those modules come back silently; this makes it loud.
 */
const FORBIDDEN_MODULES = [
  'codemirror-extensions-basic-setup',
  '@codemirror+lint',
  '@codemirror/lint',
];

function formatKb(bytes) {
  return `${(bytes / 1024).toFixed(1)} kB`;
}

async function main() {
  const manifest = JSON.parse(await readFile(path.join(DIST_DIR, '.vite/manifest.json'), 'utf8'));
  const entryKey = Object.keys(manifest).find((key) => manifest[key].isEntry);
  if (!entryKey) {
    throw new Error('No entry chunk found in dist/.vite/manifest.json');
  }
  const eagerKeys = new Set();
  const pending = [entryKey];
  while (pending.length > 0) {
    const key = pending.pop();
    if (eagerKeys.has(key)) continue;
    eagerKeys.add(key);
    pending.push(...(manifest[key].imports ?? []));
  }
  const eagerFiles = new Set([...eagerKeys].map((key) => manifest[key].file));

  const stats = JSON.parse(await readFile(path.join(DIST_DIR, 'bundle-stats.json'), 'utf8'));
  const chunks = stats.tree.children.map((node) => ({
    name: node.name,
    gzipBytes: sumLeafGzip(node, stats.nodeParts),
  }));

  const eagerChunks = chunks.filter((chunk) => eagerFiles.has(chunk.name));
  if (eagerChunks.length !== eagerFiles.size) {
    throw new Error('An eagerly loaded chunk is missing from dist/bundle-stats.json');
  }
  const eagerBytes = eagerChunks.reduce((total, chunk) => total + chunk.gzipBytes, 0);

  // `rollup-plugin-visualizer` only tracks JS modules that go through Rollup's module graph -
  // Tailwind's CSS output is emitted as a separate asset and never shows up in `stats.tree`, so
  // it's measured directly here (real single-stream gzip, not the leaf-sum approximation above).
  const assetsDir = path.join(DIST_DIR, 'assets');
  const cssFiles = (await readdir(assetsDir)).filter((file) => file.endsWith('.css'));
  const cssChunks = await Promise.all(
    cssFiles.map(async (file) => ({
      name: `assets/${file}`,
      gzipBytes: gzipSync(await readFile(path.join(assetsDir, file))).byteLength,
    })),
  );

  const allChunks = [...chunks, ...cssChunks];
  const totalBytes = allChunks.reduce((total, chunk) => total + chunk.gzipBytes, 0);

  console.log('Bundle budget report');
  console.log('---------------------');
  for (const chunk of [...allChunks].sort((a, b) => b.gzipBytes - a.gzipBytes)) {
    const marker = eagerFiles.has(chunk.name) ? ' (eager)' : '';
    console.log(`${formatKb(chunk.gzipBytes).padStart(10)}  ${chunk.name}${marker}`);
  }
  console.log('---------------------');
  console.log(`Eager:       ${formatKb(eagerBytes)} (budget ${formatKb(EAGER_BUDGET_BYTES)})`);
  console.log(`Total:       ${formatKb(totalBytes)} (budget ${formatKb(TOTAL_BUDGET_BYTES)})`);
  const studio = await studioFirstLoad(manifest);
  console.log(`Studio:      ${formatKb(studio.bytes)} (budget ${formatKb(STUDIO_BUDGET_BYTES)})`);

  const failures = [];
  const names = moduleNames(stats.tree);
  for (const forbidden of FORBIDDEN_MODULES) {
    if (names.some((name) => name.includes(forbidden))) {
      failures.push(
        `the bundle contains ${forbidden}: the trimmed editor setup is not being used (see FORBIDDEN_MODULES)`,
      );
    }
  }
  // The editable Write view's editor (ProseMirror) is its own chunk, fetched only when a Write view
  // is first made editable: nothing may import it statically (the entry, the studio, the read-only
  // view and the Source view must not pay for it), which is also what the raised total budget
  // above assumes.
  const editorChunks = stats.tree.children
    .filter((node) => moduleNames(node).some((name) => name.includes('prosemirror-view')))
    .map((node) => node.name);
  const editorKeys = Object.entries(manifest)
    .filter(([, value]) => editorChunks.includes(value.file))
    .map(([key]) => key);
  if (editorKeys.length === 0)
    failures.push('no chunk contains prosemirror-view (is the editor still lazy-loaded?)');
  for (const [key, value] of Object.entries(manifest)) {
    const staticImports = (value.imports ?? []).filter((target) => editorKeys.includes(target));
    if (staticImports.length > 0) {
      failures.push(
        `${key} imports the editor chunk statically; it must only be loaded with import()`,
      );
    }
  }
  if (eagerBytes > EAGER_BUDGET_BYTES) {
    failures.push(
      `eagerly loaded JS ${formatKb(eagerBytes)} exceeds budget ${formatKb(EAGER_BUDGET_BYTES)}`,
    );
  }
  if (totalBytes > TOTAL_BUDGET_BYTES) {
    failures.push(`total ${formatKb(totalBytes)} exceeds budget ${formatKb(TOTAL_BUDGET_BYTES)}`);
  }
  if (studio.routes !== 2) {
    failures.push('the studio route chunks are not in the manifest: update STUDIO_ROUTES');
  } else if (studio.bytes > STUDIO_BUDGET_BYTES) {
    failures.push(
      `studio first load ${formatKb(studio.bytes)} exceeds budget ${formatKb(STUDIO_BUDGET_BYTES)}`,
    );
  }

  if (failures.length > 0) {
    console.error(`\nBundle budget exceeded: ${failures.join('; ')}`);
    process.exitCode = 1;
  }
}

await main();
