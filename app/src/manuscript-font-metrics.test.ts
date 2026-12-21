import pkg from '@fontsource-variable/stix-two-text/index.css?raw';
import { describe, expect, it } from 'vitest';

import { P_CLASS } from '@/features/editor/wysiwyg/schema';
import css from './index.css?raw';

/*
 * The manuscript serif is re-declared in `index.css` with ascent/descent overrides so an inline fill
 * (a comment's highlight, a `<mark>`, the selection) spans the whole prose line. The numbers are tied
 * to the font's own metrics (ascent 0.76em, descent 0.24em, measured in Chromium) and to the prose
 * line height: if either changes, the fill no longer meets the line, or the baseline moves.
 */
const FONT_ASCENT = 0.76;
const FONT_DESCENT = 0.24;

describe('manuscript serif metrics (highlights span the line)', () => {
  const faces = [...css.matchAll(/@font-face \{([^}]*ascent-override[^}]*)\}/g)].map((m) => m[1]!);

  it("overrides every face the font package declares, with the package's files and ranges", () => {
    const squash = (text: string) => text.replace(/\s+/g, '');
    const ranges = [...pkg.matchAll(/unicode-range: ([^;]+);/g)].map((m) => squash(m[1]!));
    expect(faces).toHaveLength(ranges.length);
    for (const range of ranges)
      expect(faces.some((face) => squash(face).includes(range))).toBe(true);
  });

  it('adds up to the prose line height and keeps the baseline where the font puts it', () => {
    expect(P_CLASS).toContain('leading-relaxed'); // 1.625
    for (const face of faces) {
      const ascent = Number(/ascent-override: ([\d.]+)%/.exec(face)![1]) / 100;
      const descent = Number(/descent-override: ([\d.]+)%/.exec(face)![1]) / 100;
      expect(ascent + descent).toBeCloseTo(1.625, 3);
      expect(ascent - descent).toBeCloseTo(FONT_ASCENT - FONT_DESCENT, 3);
    }
  });
});
