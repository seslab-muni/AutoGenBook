import {
  detectPlatform,
  matchesKeyboardEvent,
  type HotkeyPlatform,
  type RegisterableHotkeyChord,
} from '@tanstack/hotkeys';

/**
 * Where a binding is listened for. A key means one thing per place: `app` keys work anywhere on the
 * page (the editors included), the others only while focus is in that part of the studio.
 *
 * - `outline`: a row of the outline tree (`OutlinePane`'s key handler).
 * - `write`: the Write view's ProseMirror keymap (`wysiwyg/plugins.ts`).
 * - `source`: the Source view's CodeMirror keymap (`components/section-editor.tsx`).
 * - `pane`: the pane around both editors (`margin/selection-layer.tsx`).
 * - `composer`: a comment or prompt text box.
 */
export type ShortcutPlace = 'app' | 'outline' | 'write' | 'source' | 'pane' | 'composer';

export interface Binding {
  /** What the key does, as the shortcut list names it. */
  readonly title: string;
  /** The first one is the default, shown in menus and hints; the rest are secondary keys. */
  readonly keys: readonly [RegisterableHotkeyChord, ...RegisterableHotkeyChord[]];
  /** A Mac's own keys, in place of `keys` there (where macOS keeps a key, or Ctrl is not `Mod`). */
  readonly mac?: readonly [RegisterableHotkeyChord, ...RegisterableHotkeyChord[]];
  readonly where: readonly ShortcutPlace[];
}

/**
 * Every keyboard shortcut of the app, keyed by the command it runs: the one table the hotkey
 * listeners, the editors' keymaps, the shortcut list and every hint (menus, tooltips,
 * `aria-keyshortcuts`) are made from. `Mod` is Ctrl, or ⌘ on a Mac. A key in brackets (`[KeyM]`) is
 * the physical key at that place on a US keyboard, whatever the layout types there; any other key
 * is the character it types (with TanStack Hotkeys' fallback to the key's place where a layout
 * types another letter, e.g. a Cyrillic one). Keys that only type or move the caret (Enter,
 * Backspace, Tab, Ctrl+A ...) are not shortcuts and stay in the editors' own keymaps.
 *
 * Defaults use Ctrl/⌘ or Ctrl/⌘+Shift only (issue #290): Ctrl+Alt is AltGr on Windows, which types
 * characters on many layouts (Czech: dead keys on the digits, `ł` on K). The old Ctrl+Alt keys stay
 * as secondary keys; a character typed with AltGr still never fires them. See the table of which
 * combinations reach the page in `docs/WEB_UI.md`.
 */
export const BINDINGS = {
  // The command palette (issue #288), from anywhere, the editors included. Firefox keeps
  // Ctrl+Shift+P for a private window: F1 there, or Ctrl+P and `>`.
  'palette.commands': { title: 'Commands', keys: ['Mod+Shift+P', 'F1'], where: ['app'] },
  'palette.goto': { title: 'Go to a section or project', keys: ['Mod+P'], where: ['app'] },
  // Free in the three browsers; the Source view's own Ctrl+F still searches the open section.
  'palette.search': { title: 'Search in the book', keys: ['Mod+Shift+F'], where: ['app'] },

  // The outline tree (issue #185): the row with focus.
  'outline.rename': { title: 'Rename', keys: ['F2', 'Enter'], where: ['outline'] },
  'outline.brief': { title: 'Edit brief', keys: ['Alt+Enter'], where: ['outline'] },
  'outline.moveUp': { title: 'Move up', keys: ['Alt+ArrowUp'], where: ['outline'] },
  'outline.moveDown': { title: 'Move down', keys: ['Alt+ArrowDown'], where: ['outline'] },
  'outline.outdent': { title: 'Outdent', keys: ['Alt+ArrowLeft'], where: ['outline'] },
  'outline.indent': { title: 'Indent', keys: ['Alt+ArrowRight'], where: ['outline'] },
  'outline.delete': { title: 'Delete', keys: ['Delete'], where: ['outline'] },
  'outline.menu': { title: 'Row menu', keys: ['Shift+F10', 'ContextMenu'], where: ['outline'] },
  // (Ctrl as well as ⌘ on a Mac, as the tree always took them.)
  'outline.undo': {
    title: 'Undo',
    keys: ['Mod+Z'],
    mac: ['Mod+Z', 'Control+Z'],
    where: ['outline'],
  },
  'outline.redo': {
    title: 'Redo',
    keys: ['Mod+Shift+Z', 'Mod+Y'],
    mac: ['Mod+Shift+Z', 'Mod+Y', 'Control+Shift+Z', 'Control+Y'],
    where: ['outline'],
  },

  // The Write view (ProseMirror) and the Source view (CodeMirror). The formatting keys run the same
  // commands as the formatting toolbar in both views (`features/editor/format/`, issue #487); undo
  // and redo are each editor's own history (CodeMirror binds its own keys for it).
  'editor.save': { title: 'Save now', keys: ['Mod+S'], where: ['write', 'source'] },
  'editor.undo': { title: 'Undo', keys: ['Mod+Z'], where: ['write'] },
  'editor.redo': { title: 'Redo', keys: ['Mod+Shift+Z', 'Mod+Y'], where: ['write'] },
  'editor.bold': { title: 'Bold', keys: ['Mod+B'], where: ['write', 'source'] },
  'editor.italic': { title: 'Italic', keys: ['Mod+I'], where: ['write', 'source'] },
  'editor.code': { title: 'Inline code', keys: ['Mod+E'], where: ['write', 'source'] },
  'editor.link': { title: 'Link', keys: ['Mod+K'], where: ['write', 'source'] },
  // B for bibliography: Ctrl+Shift+K deletes a line in the Source view and opens Firefox's console,
  // Ctrl+Shift+C is the browsers' element picker.
  'editor.cite': {
    title: 'Insert citation',
    keys: ['Mod+Shift+B', 'Mod+Alt+K'],
    where: ['write', 'source'],
  },
  // The digit row with Shift: paragraph and headings, then lists and quote. A Mac takes ⌘⇧3/4/5 for
  // screenshots: ⌘⌥ there.
  'editor.paragraph': {
    title: 'Paragraph',
    keys: ['Mod+Shift+0', 'Mod+Alt+0'],
    mac: ['Mod+Alt+0'],
    where: ['write', 'source'],
  },
  'editor.heading1': {
    title: 'Heading 1',
    keys: ['Mod+Shift+1', 'Mod+Alt+1'],
    mac: ['Mod+Alt+1'],
    where: ['write', 'source'],
  },
  'editor.heading2': {
    title: 'Heading 2',
    keys: ['Mod+Shift+2', 'Mod+Alt+2'],
    mac: ['Mod+Alt+2'],
    where: ['write', 'source'],
  },
  'editor.heading3': {
    title: 'Heading 3',
    keys: ['Mod+Shift+3', 'Mod+Alt+3'],
    mac: ['Mod+Alt+3'],
    where: ['write', 'source'],
  },
  'editor.heading4': {
    title: 'Heading 4',
    keys: ['Mod+Shift+4', 'Mod+Alt+4'],
    mac: ['Mod+Alt+4'],
    where: ['write', 'source'],
  },
  'editor.heading5': {
    title: 'Heading 5',
    keys: ['Mod+Shift+5', 'Mod+Alt+5'],
    mac: ['Mod+Alt+5'],
    where: ['write', 'source'],
  },
  'editor.heading6': {
    title: 'Heading 6',
    keys: ['Mod+Shift+6', 'Mod+Alt+6'],
    mac: ['Mod+Alt+6'],
    where: ['write', 'source'],
  },
  'editor.orderedList': {
    title: 'Numbered list',
    keys: ['Mod+Shift+7'],
    where: ['write', 'source'],
  },
  'editor.bulletList': { title: 'Bullet list', keys: ['Mod+Shift+8'], where: ['write', 'source'] },
  'editor.quote': { title: 'Quote', keys: ['Mod+Shift+9'], where: ['write', 'source'] },

  // Around both editors: the selection's comment and copilot prompt. The old keys by the key's
  // place, so a Mac's Option (which types µ or π there) still takes them; on a Mac Ctrl+⌥ too
  // (⌘⌥M is the system's "minimise all").
  'selection.comment': {
    title: 'Comment on the selection',
    keys: ['Mod+Shift+M', 'Mod+Alt+[KeyM]'],
    mac: ['Mod+Shift+M', 'Control+Alt+[KeyM]', 'Mod+Alt+[KeyM]'],
    where: ['pane'],
  },
  'selection.prompt': {
    title: 'Prompt the copilot about the selection',
    keys: ['Mod+Shift+Space', 'Mod+Alt+[KeyP]'],
    mac: ['Mod+Shift+Space', 'Control+Alt+[KeyP]', 'Mod+Alt+[KeyP]'],
    where: ['pane'],
  },

  // A comment or prompt being written.
  'composer.send': {
    title: 'Send',
    keys: ['Mod+Enter'],
    mac: ['Mod+Enter', 'Control+Enter'],
    where: ['composer'],
  },
} as const satisfies Record<string, Binding>;

export type ShortcutId = keyof typeof BINDINGS;

/** The platform the keys are resolved and shown for (`Mod` is ⌘ on `mac`, Ctrl elsewhere). */
export const PLATFORM: HotkeyPlatform = detectPlatform();

/** Every key of `id` on `platform`: the default first. */
export function shortcutKeys(
  id: ShortcutId,
  platform: HotkeyPlatform = PLATFORM,
): readonly RegisterableHotkeyChord[] {
  const binding: Binding = BINDINGS[id];
  return platform === 'mac' && binding.mac ? binding.mac : binding.keys;
}

/** Whether `event` is one of the keys bound to `id`. */
export function matchesShortcut(
  event: KeyboardEvent,
  id: ShortcutId,
  platform: HotkeyPlatform = PLATFORM,
): boolean {
  return shortcutKeys(id, platform).some((key) => matchesKeyboardEvent(event, key, platform));
}

export function isShortcutId(id: string): id is ShortcutId {
  return Object.hasOwn(BINDINGS, id);
}

/** The Write view's commands that have a key in the app's table (and a palette entry, #289). */
export type EditorCommandId = Extract<
  ShortcutId,
  | 'editor.undo'
  | 'editor.redo'
  | 'editor.bold'
  | 'editor.italic'
  | 'editor.code'
  | 'editor.link'
  | 'editor.cite'
  | 'editor.paragraph'
  | 'editor.heading1'
  | 'editor.heading2'
  | 'editor.heading3'
  | 'editor.heading4'
  | 'editor.heading5'
  | 'editor.heading6'
  | 'editor.orderedList'
  | 'editor.bulletList'
  | 'editor.quote'
  | 'editor.save'
>;
