import { HighlightStyle, syntaxHighlighting } from '@codemirror/language';
import type { Extension } from '@codemirror/state';
import { EditorView } from '@codemirror/view';
import { tags } from '@lezer/highlight';

/**
 * The Source view's dark theme (#414): One Dark's look - its backgrounds and hues - with every token
 * colour lightened until it holds 4.5:1 on each background text is drawn on: the editor, the active
 * line, the selection and the active line over a selection. Search and selection matches and
 * brackets are outlined rather than tinted, so no tint stacks on a selection under the text. Plain
 * text and comments differ in lightness and hue as well as style. `@uiw/react-codemirror`'s built-in
 * `'dark'` is One Dark itself, whose coral, cyan, blue, violet and grey sit at 3-4.3:1; the light
 * theme stays CodeMirror's.
 */
const color = {
  text: '#e1e4e9',
  comment: '#b0b8ca',
  chalky: '#e5c07b',
  coral: '#eda5ab',
  cyan: '#76c4cd',
  malibu: '#7fbef2',
  sage: '#99c47b',
  whiskey: '#deaf86',
  violet: '#d9a5e9',
  invalid: '#ffffff',
  background: '#282c34',
  panel: '#21252b',
  highlight: '#2c313a',
  tooltip: '#353a42',
  selection: '#3e4451',
  cursor: '#528bff',
  gutter: '#9ba3b4',
} as const;

/**
 * Every background the content's text is drawn on (translucent ones over the colour named in
 * `under`, the editor's by default). Search and selection matches and brackets are outlined, not
 * tinted, so the only stack is the active line's tint over a selection.
 */
const backgrounds = {
  editor: { color: color.background },
  activeLine: { color: '#6699ff0b' },
  selection: { color: color.selection },
  selectedActiveLine: { color: '#6699ff0b', under: color.selection },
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
    '.cm-searchMatch': { outline: '1px solid #6e9bff' },
    '.cm-searchMatch.cm-searchMatch-selected': { outline: '2px solid #b3cdff' },
    '.cm-activeLine': { backgroundColor: backgrounds.activeLine.color },
    '.cm-selectionMatch': { outline: '1px dashed #8fbf6a' },
    '&.cm-focused .cm-matchingBracket, &.cm-focused .cm-nonmatchingBracket': {
      outline: '1px solid #bad0f8aa',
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
  { tag: tags.meta, color: color.comment },
  // One rule per tag: a second rule for the same tag would replace this one's colour.
  { tag: tags.comment, color: color.comment, fontStyle: 'italic' },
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
