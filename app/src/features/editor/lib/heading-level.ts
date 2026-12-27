/**
 * The levels a section's own headings take in the assembled document (`engine/assemble/markdown.py`,
 * `normalize_body`): a section of outline level `L` has the heading `#` x (L+1), its body's headings
 * come below it, so the body's levels are relative - heading 1 is the first level below the section
 * (`firstLevel`), heading 2 the next, capped at 6; a section at the bottom has none. Both editor
 * views use it (`wysiwyg/formatting.ts`, `format/source-format.ts`).
 */

/** The section's first heading level (7 or more: the section can have no headings). */
export type FirstHeadingLevel = () => number;

/** The document level of the section's heading `n` (1..6), or null when there is none. */
export function headingLevel(firstLevel: FirstHeadingLevel, n: number): number | null {
  const first = Math.max(1, Math.floor(firstLevel()));
  return first > 6 ? null : Math.min(6, first + n - 1);
}
