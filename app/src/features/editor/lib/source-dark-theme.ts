import { HighlightStyle, syntaxHighlighting } from '@codemirror/language';
import type { Extension } from '@codemirror/state';
import { EditorView } from '@codemirror/view';
import { tags } from '@lezer/highlight';

/**
 * The Source view's dark theme (#414): One Dark's look - its backgrounds and hues - with every token
 * colour lightened until it holds 4.5:1 on each background text is drawn on (the editor, the active
 * line, the selection, a search or selection match, a matching bracket), and those match backgrounds
 * kept no lighter than the selection. Plain text and comments differ in lightness and hue as well as
 * style, so no two token kinds share a colour. `@uiw/react-codemirror`'s built-in `'dark'` is One Dark
 * itself, whose coral, cyan, blue, violet and grey sit at 3-4.3:1; the light theme stays CodeMirror's.
 */
const color = {
  text: '#d0d4dc',
  comment: '#aab3c6',
  chalky: '#e5c07b',
  coral: '#ec9fa5',
  cyan: '#6bbfc9',
  malibu: '#76b9f1',
  sage: '#98c379',
  whiskey: '#dba87c',
  violet: '#d69fe7',
  invalid: '#ffffff',
  background: '#282c34',
  panel: '#21252b',
  highlight: '#2c313a',
  tooltip: '#353a42',
  selection: '#3e4451',
  cursor: '#528bff',
  gutter: '#9ba3b4',
} as const;

/** Every background the content's text is drawn on (translucent ones over `color.background`). */
const backgrounds = {
  editor: color.background,
  activeLine: '#6699ff0b',
  selection: color.selection,
  searchMatch: '#72a1ff2e',
  searchMatchSelected: '#6199ff2f',
  selectionMatch: '#aafe6614',
  matchingBracket: '#bad0f81f',
} as const;

const chrome = EditorView.theme(
  {
    '&': { color: color.text, backgroundColor: color.background },
    '.cm-content': { caretColor: color.cursor },
    '.cm-cursor, .cm-dropCursor': { borderLeftColor: color.cursor },
    '&.cm-focused > .cm-scroller > .cm-selectionLayer .cm-selectionBackground, .cm-selectionBackground, .cm-content ::selection':
      { backgroundColor: color.selection },
    '.cm-panels': { backgroundColor: color.panel, color: color.text },
    '.cm-panels.cm-panels-top': { borderBottom: '2px solid black' },
    '.cm-panels.cm-panels-bottom': { borderTop: '2px solid black' },
    '.cm-searchMatch': { backgroundColor: backgrounds.searchMatch, outline: '1px solid #457dff' },
    '.cm-searchMatch.cm-searchMatch-selected': { backgroundColor: backgrounds.searchMatchSelected },
    '.cm-activeLine': { backgroundColor: backgrounds.activeLine },
    '.cm-selectionMatch': { backgroundColor: backgrounds.selectionMatch },
    '&.cm-focused .cm-matchingBracket, &.cm-focused .cm-nonmatchingBracket': {
      backgroundColor: backgrounds.matchingBracket,
      outline: '1px solid #bad0f866',
    },
    '.cm-gutters': { backgroundColor: color.background, color: color.gutter, border: 'none' },
    '.cm-activeLineGutter': { backgroundColor: color.highlight },
    '.cm-foldPlaceholder': { backgroundColor: 'transparent', border: 'none', color: '#ddd' },
    '.cm-tooltip': { border: 'none', backgroundColor: color.tooltip },
    '.cm-tooltip .cm-tooltip-arrow:before': {
      borderTopColor: 'transparent',
      borderBottomColor: 'transparent',
    },
    '.cm-tooltip .cm-tooltip-arrow:after': {
      borderTopColor: color.tooltip,
      borderBottomColor: color.tooltip,
    },
  },
  { dark: true },
);

const highlight = HighlightStyle.define([
  { tag: tags.keyword, color: color.violet },
  {
    tag: [tags.name, tags.deleted, tags.character, tags.propertyName, tags.macroName],
    color: color.coral,
  },
  { tag: [tags.function(tags.variableName), tags.labelName], color: color.malibu },
  {
    tag: [tags.color, tags.constant(tags.name), tags.standard(tags.name)],
    color: color.whiskey,
  },
  { tag: [tags.definition(tags.name), tags.separator], color: color.text },
  {
    tag: [
      tags.typeName,
      tags.className,
      tags.number,
      tags.changed,
      tags.annotation,
      tags.modifier,
      tags.self,
      tags.namespace,
    ],
    color: color.chalky,
  },
  {
    tag: [
      tags.operator,
      tags.operatorKeyword,
      tags.url,
      tags.escape,
      tags.regexp,
      tags.special(tags.string),
    ],
    color: color.cyan,
  },
  { tag: [tags.meta, tags.comment], color: color.comment },
  { tag: tags.comment, fontStyle: 'italic' },
  { tag: tags.strong, fontWeight: 'bold' },
  { tag: tags.emphasis, fontStyle: 'italic' },
  { tag: tags.strikethrough, textDecoration: 'line-through' },
  { tag: tags.link, color: color.malibu, textDecoration: 'underline' },
  { tag: tags.heading, fontWeight: 'bold', color: color.coral },
  { tag: [tags.atom, tags.bool, tags.special(tags.variableName)], color: color.whiskey },
  { tag: [tags.processingInstruction, tags.string, tags.inserted], color: color.sage },
  { tag: tags.invalid, color: color.invalid },
]);

/** The dark theme for `@uiw/react-codemirror`'s `theme` prop. */
export const sourceDarkTheme: Extension = [chrome, syntaxHighlighting(highlight)];

/** The colours and backgrounds, for the contrast test. */
export const sourceDarkColors = color;
export const sourceDarkBackgrounds = backgrounds;
