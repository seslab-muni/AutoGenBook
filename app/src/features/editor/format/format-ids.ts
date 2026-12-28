/**
 * The formatting commands of both editor views (issue #487): the formatting toolbar, the keys and
 * the command palette run them by these ids, and each view has one implementation per id (the
 * Write view's in `wysiwyg/plugins.ts` / `wysiwyg/write-format.ts`, the Source view's in
 * `source-format.ts`). An id with a key is the `ShortcutId` of that key (`commands/keys.ts`).
 *
 * Kept free of editor code: the toolbar and the palette import this, the editors' code loads with
 * the editors.
 */

export const HEADING_IDS = [
  'editor.heading1',
  'editor.heading2',
  'editor.heading3',
  'editor.heading4',
  'editor.heading5',
  'editor.heading6',
] as const;

export type HeadingId = (typeof HEADING_IDS)[number];

export const FORMAT_IDS = [
  'editor.bold',
  'editor.italic',
  'editor.code',
  'editor.link',
  'editor.paragraph',
  ...HEADING_IDS,
  'editor.bulletList',
  'editor.orderedList',
  'editor.quote',
  'editor.cite',
  'editor.math',
  'editor.displayMath',
  'editor.table',
  'editor.undo',
  'editor.redo',
] as const;

export type FormatId = (typeof FORMAT_IDS)[number];

/** The heading id of the section's heading `n` (1..6); `0` is the paragraph. */
export function headingId(n: number): HeadingId | 'editor.paragraph' {
  return n === 0 ? 'editor.paragraph' : HEADING_IDS[Math.min(6, Math.max(1, n)) - 1]!;
}

/** What a view can tell about its selection, for the toolbar's pressed and disabled states. */
export interface FormatState {
  /** The commands that would do something at the selection now. */
  readonly can: ReadonlySet<FormatId>;
  /** The formatting the selection is in (`aria-pressed`). */
  readonly active: ReadonlySet<FormatId>;
  /** The section heading the selection is in (1..6), 0 in a paragraph, null elsewhere (a list ...). */
  readonly heading: number | null;
}

export const NO_FORMAT_STATE: FormatState = {
  can: new Set(),
  active: new Set(),
  heading: null,
};

/** One view's formatting, as the toolbar and the palette use it. */
export interface FormatTarget {
  readonly view: 'write' | 'source';
  state: () => FormatState;
  /** Runs `id` on the selection (the focus goes to the text); false when it does nothing there. */
  run: (id: FormatId) => boolean;
  /** Called after every change of the view's document or selection. */
  subscribe: (listener: () => void) => () => void;
}

/** The table either view inserts: two columns, a header row and one empty row. */
export const TABLE_SKELETON = '| Column | Column |\n| --- | --- |\n|  |  |';

/** Where the first header cell's text sits in `TABLE_SKELETON` (selected after an insert). */
export const TABLE_FIRST_CELL = { from: 2, to: 8 } as const;

/** How many headings a section can hold below its own: its heading 1 sits at `firstLevel` (7: none). */
export function headingCount(firstLevel: number): number {
  return Math.max(0, Math.min(6, 7 - Math.max(1, Math.floor(firstLevel))));
}
