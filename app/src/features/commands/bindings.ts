import {
  detectPlatform,
  formatForAria,
  formatForDisplay,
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
  /** The first one is the default, shown in menus and hints; the rest are secondary keys. */
  readonly keys: readonly [RegisterableHotkeyChord, ...RegisterableHotkeyChord[]];
  /** More secondary keys on a Mac only (where Ctrl is not `Mod`, so they cannot repeat a key above). */
  readonly mac?: readonly RegisterableHotkeyChord[];
  /** On a Mac the first `mac` key is the default (shown first): the usual one is the system's there. */
  readonly macFirst?: boolean;
  readonly where: readonly ShortcutPlace[];
}

/**
 * Every keyboard shortcut of the app, keyed by the command it runs: the one table the hotkey
 * listeners, the editors' keymaps and every hint (menus, tooltips, `aria-keyshortcuts`) are made
 * from. `Mod` is Ctrl, or ⌘ on a Mac. A key in brackets (`[KeyM]`) is the physical key at that
 * place on a US keyboard, whatever the layout types there; any other key is the character it types
 * (with TanStack Hotkeys' fallback to the key's place where a layout types another letter, e.g. a
 * Cyrillic one). Keys that only type or move the caret (Enter, Backspace, Tab, Ctrl+A ...) are not
 * shortcuts and stay in the editors' own keymaps.
 */
export const BINDINGS = {
  // The outline tree (issue #185): the row with focus.
  'outline.rename': { keys: ['F2', 'Enter'], where: ['outline'] },
  'outline.brief': { keys: ['Alt+Enter'], where: ['outline'] },
  'outline.moveUp': { keys: ['Alt+ArrowUp'], where: ['outline'] },
  'outline.moveDown': { keys: ['Alt+ArrowDown'], where: ['outline'] },
  'outline.outdent': { keys: ['Alt+ArrowLeft'], where: ['outline'] },
  'outline.indent': { keys: ['Alt+ArrowRight'], where: ['outline'] },
  'outline.delete': { keys: ['Delete'], where: ['outline'] },
  'outline.menu': { keys: ['Shift+F10', 'ContextMenu'], where: ['outline'] },
  // (Ctrl as well as ⌘ on a Mac, as the tree always took them.)
  'outline.undo': { keys: ['Mod+Z'], mac: ['Control+Z'], where: ['outline'] },
  'outline.redo': {
    keys: ['Mod+Shift+Z', 'Mod+Y'],
    mac: ['Control+Shift+Z', 'Control+Y'],
    where: ['outline'],
  },

  // The Write view (ProseMirror) and the Source view (CodeMirror).
  'editor.save': { keys: ['Mod+S'], where: ['write', 'source'] },
  'editor.undo': { keys: ['Mod+Z'], where: ['write'] },
  'editor.redo': { keys: ['Mod+Shift+Z', 'Mod+Y'], where: ['write'] },
  'editor.bold': { keys: ['Mod+B'], where: ['write'] },
  'editor.italic': { keys: ['Mod+I'], where: ['write'] },
  'editor.code': { keys: ['Mod+E'], where: ['write'] },
  'editor.link': { keys: ['Mod+K'], where: ['write'] },
  'editor.cite': { keys: ['Mod+Alt+K'], where: ['write'] },
  'editor.paragraph': { keys: ['Mod+Alt+0'], where: ['write'] },
  'editor.heading1': { keys: ['Mod+Alt+1'], where: ['write'] },
  'editor.heading2': { keys: ['Mod+Alt+2'], where: ['write'] },
  'editor.heading3': { keys: ['Mod+Alt+3'], where: ['write'] },
  'editor.heading4': { keys: ['Mod+Alt+4'], where: ['write'] },
  'editor.heading5': { keys: ['Mod+Alt+5'], where: ['write'] },
  'editor.heading6': { keys: ['Mod+Alt+6'], where: ['write'] },
  'editor.orderedList': { keys: ['Mod+Shift+7'], where: ['write'] },
  'editor.bulletList': { keys: ['Mod+Shift+8'], where: ['write'] },
  'editor.quote': { keys: ['Mod+Shift+9'], where: ['write'] },

  // Around both editors: the selection's comment and copilot prompt. By the key's place, so a Mac's
  // Option (which types µ or π on these keys) still takes them; on a Mac Ctrl works too (⌘⌥M is
  // the system's "minimise all").
  'selection.comment': {
    keys: ['Mod+Alt+[KeyM]'],
    mac: ['Control+Alt+[KeyM]'],
    macFirst: true,
    where: ['pane'],
  },
  'selection.prompt': {
    keys: ['Mod+Alt+[KeyP]'],
    mac: ['Control+Alt+[KeyP]'],
    macFirst: true,
    where: ['pane'],
  },

  // A comment or prompt being written.
  'composer.send': { keys: ['Mod+Enter'], mac: ['Control+Enter'], where: ['composer'] },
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
  if (platform !== 'mac' || !binding.mac) return binding.keys;
  return binding.macFirst ? [...binding.mac, ...binding.keys] : [...binding.keys, ...binding.mac];
}

/** Whether `event` is one of the keys bound to `id`. */
export function matchesShortcut(
  event: KeyboardEvent,
  id: ShortcutId,
  platform: HotkeyPlatform = PLATFORM,
): boolean {
  return shortcutKeys(id, platform).some((key) => matchesKeyboardEvent(event, key, platform));
}

/**
 * The default key of `id` as the platform writes it: `Ctrl+Alt+K` on Windows and Linux, `⌥⌘K` on a
 * Mac (its menus write the symbols without spaces).
 */
export function shortcutLabel(id: ShortcutId, platform: HotkeyPlatform = PLATFORM): string {
  const key = shortcutKeys(id, platform)[0]!;
  return platform === 'mac'
    ? formatForDisplay(key, { platform, separatorToken: '' })
    : formatForDisplay(key, { platform, keyLabels: { Delete: 'Del', Enter: 'Enter' } });
}

/** Every key of `id` for `aria-keyshortcuts` (space-separated alternatives). */
export function shortcutAria(id: ShortcutId, platform: HotkeyPlatform = PLATFORM): string {
  return shortcutKeys(id, platform)
    .map((key) => formatForAria(key, { platform }))
    .filter((value): value is string => Boolean(value))
    .join(' ');
}

const EDITOR_MODIFIERS: Record<string, string> = {
  Mod: 'Mod',
  Control: 'Ctrl',
  Ctrl: 'Ctrl',
  Alt: 'Alt',
  Shift: 'Shift',
  Meta: 'Meta',
  Cmd: 'Meta',
};

/**
 * A key in the ProseMirror / CodeMirror keymap notation (`Mod-Alt-k`): both take modifiers joined
 * by `-`, a letter in lower case (Shift is written as a modifier), any other key by its
 * `KeyboardEvent.key` name. A physical key (`[KeyM]`) has no such name: it is refused.
 */
export function editorKeyName(key: RegisterableHotkeyChord): string {
  if (typeof key !== 'string') throw new Error('Editor keymaps take string keys only');
  const parts = key.split('+');
  const last = parts.pop() ?? '';
  if (last.startsWith('[')) throw new Error(`An editor keymap cannot bind the physical key ${key}`);
  const modifiers = parts.map((part) => {
    const name = EDITOR_MODIFIERS[part];
    if (!name) throw new Error(`Unknown modifier ${part} in ${key}`);
    return name;
  });
  const name = last.length === 1 ? last.toLowerCase() : last;
  return [...modifiers, name].join('-');
}

/** Every key of `id` in the editors' keymap notation (see `editorKeyName`). */
export function editorKeys(id: ShortcutId): string[] {
  return shortcutKeys(id).map(editorKeyName);
}

/** A ProseMirror / CodeMirror keymap object: each key of `id` runs `command`. */
export function editorKeymap<T>(id: ShortcutId, command: T): Record<string, T> {
  return Object.fromEntries(editorKeys(id).map((key) => [key, command]));
}

export function isShortcutId(id: string): id is ShortcutId {
  return Object.hasOwn(BINDINGS, id);
}
