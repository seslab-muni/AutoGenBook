import { describe, expect, it } from 'vitest';

import { sourceDarkBackgrounds, sourceDarkColors } from './source-dark-theme';

type Rgb = [number, number, number];

function parse(hex: string): { rgb: Rgb; alpha: number } {
  const h = hex.replace('#', '');
  const rgb = [0, 2, 4].map((i) => parseInt(h.slice(i, i + 2), 16) / 255) as Rgb;
  return { rgb, alpha: h.length === 8 ? parseInt(h.slice(6, 8), 16) / 255 : 1 };
}

/** `hex` (possibly translucent) drawn over `under` (opaque). */
function over(hex: string, under: string): Rgb {
  const { rgb, alpha } = parse(hex);
  const base = parse(under).rgb;
  return rgb.map((c, i) => alpha * c + (1 - alpha) * base[i]!) as Rgb;
}

function luminance([r, g, b]: Rgb): number {
  const lin = (c: number) => (c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4);
  return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b);
}

function contrast(a: Rgb, b: Rgb): number {
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x) as [number, number];
  return (hi + 0.05) / (lo + 0.05);
}

/** CIELAB distance (ΔE 1976): how far apart two colours look. */
function distance(a: Rgb, b: Rgb): number {
  const lab = ([r, g, b]: Rgb) => {
    const lin = (c: number) => (c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4);
    const [lr, lg, lb] = [lin(r), lin(g), lin(b)];
    const x = (0.4124 * lr + 0.3576 * lg + 0.1805 * lb) / 0.95047;
    const y = 0.2126 * lr + 0.7152 * lg + 0.0722 * lb;
    const z = (0.0193 * lr + 0.1192 * lg + 0.9505 * lb) / 1.08883;
    const f = (t: number) => (t > 0.008856 ? Math.cbrt(t) : 7.787 * t + 16 / 116);
    return [116 * f(y) - 16, 500 * (f(x) - f(y)), 200 * (f(y) - f(z))];
  };
  const [p, q] = [lab(a), lab(b)];
  return Math.hypot(p[0]! - q[0]!, p[1]! - q[1]!, p[2]! - q[2]!);
}

const TOKENS = [
  'text',
  'comment',
  'chalky',
  'coral',
  'cyan',
  'malibu',
  'sage',
  'whiskey',
  'violet',
] as const;

describe('the dark Source view palette (#414)', () => {
  it('holds 4.5:1 for every token on every background text is drawn on', () => {
    for (const token of TOKENS) {
      for (const [name, background] of Object.entries(sourceDarkBackgrounds)) {
        const under = 'under' in background ? background.under : sourceDarkColors.background;
        const ratio = contrast(parse(sourceDarkColors[token]).rgb, over(background.color, under));
        expect(ratio, `${token} on ${name}`).toBeGreaterThanOrEqual(4.5);
      }
    }
  });

  it('keeps the token kinds apart', () => {
    for (const [i, a] of TOKENS.entries()) {
      for (const b of TOKENS.slice(i + 1)) {
        const d = distance(parse(sourceDarkColors[a]).rgb, parse(sourceDarkColors[b]).rgb);
        expect(d, `${a} / ${b}`).toBeGreaterThan(12);
      }
    }
  });
});
