// Builds the landing page (issue #355) into dist-landing/: one HTML file per language, plus its
// stylesheet, script and font files under landing/ with a content hash in their names. Static
// files for nginx (app/nginx.conf.template serves `/`); no app bundle, no third-party request.
//
//   node scripts/build-landing.mjs [outDir]
//
// The product's name comes from src/lib/app-name.ts, the colours, radius and font from the app's
// own src/index.css and @fontsource-variable/plus-jakarta-sans, the texts from landing/texts.json.
import { createHash } from 'node:crypto';
import { mkdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

import { APP_NAME } from '../src/lib/app-name.ts';

const APP = join(dirname(fileURLToPath(import.meta.url)), '..');
const SOURCE = join(APP, 'landing');
const OUT = process.argv[2] ? resolve(process.argv[2]) : join(APP, 'dist-landing');
export const LANGUAGES = ['en', 'cs'];

const read = (path) => readFileSync(path, 'utf8');
const hash = (content) => createHash('sha256').update(content).digest('hex').slice(0, 10);

function escapeHtml(value) {
  return String(value)
    .replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;');
}

/** The app's `:root { ... }` and `.dark { ... }` token blocks, the dark one for a dark system. */
function tokens() {
  const css = read(join(APP, 'src', 'index.css'));
  const block = (selector) => {
    const match = new RegExp(`(?:^|\\n)${selector.replace('.', '\\.')} \\{([^}]*)\\}`).exec(css);
    if (!match) throw new Error(`src/index.css has no ${selector} block`);
    return match[1];
  };
  return [
    `:root {${block(':root')}  --field-border: color-mix(in oklch, var(--muted-foreground) 85%, var(--background));\n}`,
    `@media (prefers-color-scheme: dark) {\n  :root {${block('.dark')}  }\n}`,
  ].join('\n');
}

/** The Latin and Latin Extended faces of the app's sans font (Czech needs both). */
function fonts(emit) {
  const root = join(APP, 'node_modules', '@fontsource-variable', 'plus-jakarta-sans');
  const css = read(join(root, 'index.css'));
  return ['latin-ext', 'latin']
    .map((subset) => {
      const file = `plus-jakarta-sans-${subset}-wght-normal.woff2`;
      const face = new RegExp(`@font-face \\{[^}]*${file}[^}]*\\}`).exec(css);
      if (!face) throw new Error(`no ${file} face in @fontsource-variable/plus-jakarta-sans`);
      const url = emit(file, readFileSync(join(root, 'files', file)));
      return face[0].replace(/url\([^)]*\)/, `url(${url})`);
    })
    .join('\n');
}

export function buildLanding(out = OUT) {
  // Only what an earlier build wrote goes: whatever else is in `out` stays.
  rmSync(join(out, 'landing'), { recursive: true, force: true });
  for (const lang of LANGUAGES) rmSync(join(out, `${lang}.html`), { force: true });
  mkdirSync(join(out, 'landing'), { recursive: true });
  const emit = (name, content) => {
    const dot = name.lastIndexOf('.');
    const hashed = `${name.slice(0, dot)}.${hash(content)}${name.slice(dot)}`;
    writeFileSync(join(out, 'landing', hashed), content);
    return `/landing/${hashed}`;
  };

  const css = emit(
    'landing.css',
    read(join(SOURCE, 'landing.css')).replace('/* @tokens */', `${fonts(emit)}\n${tokens()}`),
  );
  const js = emit('landing.js', read(join(SOURCE, 'landing.js')));
  const template = read(join(SOURCE, 'index.html')).replace(/<!--[\s\S]*?-->\n/, '');
  const texts = JSON.parse(read(join(SOURCE, 'texts.json')));
  const keys = Object.keys(texts.en);

  for (const lang of LANGUAGES) {
    const own = texts[lang];
    const missing = keys.filter((key) => !own[key]);
    if (missing.length) throw new Error(`texts.json: ${lang} lacks ${missing.join(', ')}`);
    const values = {
      lang,
      otherLang: LANGUAGES.find((other) => other !== lang),
      name: escapeHtml(APP_NAME),
      css,
      js,
      currentEn: lang === 'en' ? 'aria-current="page"' : '',
      currentCs: lang === 'cs' ? 'aria-current="page"' : '',
    };
    const html = template.replace(/\{\{([\w.]+)\}\}/g, (whole, key) => {
      if (key.startsWith('text.')) {
        const text = own[key.slice(5)];
        if (text === undefined) throw new Error(`landing/index.html: unknown text ${key}`);
        // The thank-you line never breaks "e-mail" at its hyphen ("Odpovíme vám e-" / "mailem");
        // labels keep the plain hyphen, which voice control and search match.
        const html = escapeHtml(text);
        return key === 'text.sent' ? html.replaceAll('e-mail', 'e\u2011mail') : html;
      }
      if (!(key in values)) throw new Error(`landing/index.html: unknown placeholder ${whole}`);
      return values[key];
    });
    writeFileSync(join(out, `${lang}.html`), html);
  }
  return out;
}

if (process.argv[1] && fileURLToPath(import.meta.url) === process.argv[1]) {
  console.log(`landing page built into ${buildLanding()}`);
}
