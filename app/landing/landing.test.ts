import { mkdtempSync, readFileSync, readdirSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

import { afterAll, afterEach, beforeAll, describe, expect, it, vi } from 'vitest';

import { APP_NAME } from '@/lib/app-name';

// @ts-expect-error -- a plain Node script, no type declarations
import { buildLanding } from '../scripts/build-landing.mjs';

let out: string;
const page = (lang: string) => readFileSync(join(out, `${lang}.html`), 'utf8');
const texts = JSON.parse(readFileSync(join(__dirname, 'texts.json'), 'utf8')) as Record<
  string,
  Record<string, string>
>;

beforeAll(() => {
  out = buildLanding(mkdtempSync(join(tmpdir(), 'landing-')));
});
afterAll(() => rmSync(out, { recursive: true, force: true }));

describe('the landing page build (issue #355)', () => {
  it.each(['en', 'cs'])('%s: every text, the name from one place, nothing inline', (lang) => {
    const html = page(lang);
    expect(html).toContain(`<html lang="${lang}">`);
    expect(html).toContain(`<title>${APP_NAME}</title>`);
    expect(html).toContain(`<span class="wordmark">${APP_NAME}</span>`);
    for (const text of Object.values(texts[lang]!)) {
      expect(html).toContain(
        text === texts[lang]!.sent ? text.replaceAll('e-mail', 'e\u2011mail') : text,
      );
    }
    expect(html).not.toMatch(/\sstyle=|<style|<script(?![^>]*\ssrc=)/);
    expect(html).not.toMatch(/\son[a-z]+=/);
    expect(html).not.toMatch(/(src|href)="(https?:)?\/\//);
    expect(html).not.toContain('{{');
    // Without the script the form cannot be sent (and sends nothing anywhere).
    expect(html).toMatch(/<button class="button button-primary" type="submit" disabled>/);
  });

  it('replaces only what it built in its output folder', () => {
    const folder = mkdtempSync(join(tmpdir(), 'landing-keep-'));
    writeFileSync(join(folder, 'keep.txt'), 'mine');
    buildLanding(folder);
    buildLanding(folder);
    expect(readdirSync(folder).sort()).toEqual(['cs.html', 'en.html', 'keep.txt', 'landing']);
    expect(readdirSync(join(folder, 'landing'))).toHaveLength(4);
    rmSync(folder, { recursive: true, force: true });
  });

  it('ships its own fonts and hashed files only', () => {
    const files = readdirSync(join(out, 'landing'));
    expect(files.filter((f) => f.endsWith('.woff2'))).toHaveLength(2);
    expect(files.every((f) => /\.[0-9a-f]{10}\.(css|js|woff2)$/.test(f))).toBe(true);
    const css = readFileSync(
      join(
        out,
        'landing',
        files.find((f) => f.endsWith('.css'))!,
      ),
      'utf8',
    );
    expect(css).toContain('--background: oklch(');
    expect(css).toContain('@media (prefers-color-scheme: dark)');
    expect(css).not.toMatch(/https?:\/\//);
  });
});

describe('the request form (issue #355)', () => {
  const fetchMock = vi.fn<typeof fetch>();

  function load(lang = 'en') {
    const html = page(lang);
    document.documentElement.lang = lang;
    document.body.innerHTML = /<body>([\s\S]*)<\/body>/.exec(html)![1]!;
    const script = readdirSync(join(out, 'landing')).find((f) => f.endsWith('.js'))!;
    vi.stubGlobal('fetch', fetchMock);
    new Function(readFileSync(join(out, 'landing', script), 'utf8'))();
    const form = document.querySelector<HTMLFormElement>('form.request')!;
    const field = (name: string) =>
      form.querySelector<HTMLInputElement | HTMLTextAreaElement>(`[name="${name}"]`)!;
    return {
      form,
      field,
      button: form.querySelector<HTMLButtonElement>('button[type="submit"]')!,
      sent: document.querySelector<HTMLElement>('.sent')!,
      error: (kind: string) => form.querySelector<HTMLElement>(`[data-error="${kind}"]`)!,
      fill() {
        field('displayName').value = 'Jana Nováková';
        field('email').value = 'jana.novakova@mail.muni.cz';
        field('note').value = 'Skripta\nk předmětu   PA194';
      },
      async submit() {
        form.dispatchEvent(new Event('submit', { cancelable: true }));
        await vi.waitFor(() => expect(form.getAttribute('aria-busy')).toBeNull());
      },
    };
  }

  afterEach(() => {
    fetchMock.mockReset();
    vi.unstubAllGlobals();
  });

  it('sends one tidy request and shows the same "sent" state for any accepted answer', async () => {
    const view = load();
    expect(view.button.disabled).toBe(false);
    view.fill();
    fetchMock.mockResolvedValue(new Response(null, { status: 202 }));
    await view.submit();
    expect(fetchMock).toHaveBeenCalledOnce();
    const [url, init] = fetchMock.mock.calls[0]!;
    expect(url).toBe('/api/v1/access-requests');
    expect(init?.headers).toMatchObject({ 'X-Requested-With': 'XMLHttpRequest' });
    expect(JSON.parse(String(init?.body))).toEqual({
      displayName: 'Jana Nováková',
      email: 'jana.novakova@mail.muni.cz',
      note: 'Skripta k předmětu PA194',
    });
    expect(view.form.hidden).toBe(true);
    expect(view.sent.hidden).toBe(false);
    expect(view.sent).toHaveTextContent(texts.en!.sent!.replaceAll('e-mail', 'e\u2011mail'));

    view.sent.querySelector<HTMLButtonElement>('[data-again]')!.click();
    expect(view.form.hidden).toBe(false);
    expect(view.field('displayName').value).toBe('');
    expect(document.activeElement).toBe(view.field('displayName'));
  });

  it('drops the invisible characters pasted text carries, as the API would refuse them', async () => {
    const view = load();
    view.fill();
    view.field('displayName').value = 'Jana\u200b Nováková';
    view.field('note').value = 'co\u00adoperation, team \u{1F469}\u200d\u{1F52C}\u200f';
    fetchMock.mockResolvedValue(new Response(null, { status: 202 }));
    await view.submit();
    expect(JSON.parse(String(fetchMock.mock.calls[0]![1]?.body))).toMatchObject({
      displayName: 'Jana Nováková',
      note: 'cooperation, team \u{1F469}\u{1F52C}',
    });
  });

  it('asks for a name with a letter and an ASCII address, as the API does', async () => {
    const view = load();
    view.fill();
    view.field('displayName').value = '—';
    view.field('email').value = 'jana.nov\u00e1kov\u00e1@muni.cz';
    await view.submit();
    expect(fetchMock).not.toHaveBeenCalled();
    expect(view.field('displayName').getAttribute('aria-invalid')).toBe('true');
    expect(view.field('email').getAttribute('aria-invalid')).toBe('true');
  });

  it('keeps the focus on the button while sending, and sends once', async () => {
    const view = load();
    view.fill();
    let answer: (value: Response) => void = () => undefined;
    fetchMock.mockReturnValue(new Promise((resolve) => (answer = resolve)));
    view.button.focus();
    view.form.dispatchEvent(new Event('submit', { cancelable: true }));
    view.form.dispatchEvent(new Event('submit', { cancelable: true }));
    expect(view.button.disabled).toBe(false);
    expect(view.button.getAttribute('aria-disabled')).toBe('true');
    expect(document.activeElement).toBe(view.button);
    answer(new Response(null, { status: 429 }));
    await vi.waitFor(() => expect(view.form.getAttribute('aria-busy')).toBeNull());
    expect(fetchMock).toHaveBeenCalledOnce();
    expect(view.button.hasAttribute('aria-disabled')).toBe(false);
  });

  it('checks the fields first and sends nothing when one is missing', async () => {
    const view = load();
    view.field('email').value = 'not-an-address';
    await view.submit();
    expect(fetchMock).not.toHaveBeenCalled();
    expect(view.field('displayName').getAttribute('aria-invalid')).toBe('true');
    expect(view.field('email').getAttribute('aria-invalid')).toBe('true');
  });

  it.each([
    [429, 'limited'],
    [500, 'network'],
    [422, 'network'],
  ])('says so when the answer is %s', async (status, kind) => {
    const view = load('cs');
    view.fill();
    fetchMock.mockResolvedValue(new Response(null, { status }));
    await view.submit();
    expect(view.error(kind).hidden).toBe(false);
    expect(view.form.hidden).toBe(false);
    expect(view.sent.hidden).toBe(true);
    expect(view.field('displayName').value).toBe('Jana Nováková');
  });

  it('says so when the server cannot be reached', async () => {
    const view = load();
    view.fill();
    fetchMock.mockRejectedValue(new TypeError('Failed to fetch'));
    await view.submit();
    expect(view.error('network').hidden).toBe(false);
    expect(view.error('limited').hidden).toBe(true);
  });

  it('passes the trap field on, so the API can drop the request', async () => {
    const view = load();
    view.fill();
    view.field('website').value = 'https://spam.example';
    fetchMock.mockResolvedValue(new Response(null, { status: 202 }));
    await view.submit();
    expect(JSON.parse(String(fetchMock.mock.calls[0]![1]?.body))).toMatchObject({
      website: 'https://spam.example',
    });
  });
});
