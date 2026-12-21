import {
  formatForAria,
  formatForDisplay,
  type HotkeyPlatform,
  type RegisterableHotkeyChord,
} from '@tanstack/hotkeys';

import { PLATFORM, shortcutKeys, type ShortcutId } from './keys';

/**
 * The table of keys and the matching (`keys.ts`, small enough for the eagerly loaded palette key
 * listener), with what the rest of the app makes of them: hints written for the platform and the
 * editors' keymaps.
 */
export * from './keys';

/**
 * `key` as the platform writes it: `Ctrl+Shift+B` on Windows and Linux, `⇧⌘B` on a Mac (its menus
 * write the symbols without spaces).
 */
export function keyLabel(
  key: RegisterableHotkeyChord,
  platform: HotkeyPlatform = PLATFORM,
): string {
  return platform === 'mac'
    ? formatForDisplay(key, { platform, separatorToken: '', keyLabels: { Space: 'Space' } })
    : formatForDisplay(key, {
        platform,
        keyLabels: { Delete: 'Del', Enter: 'Enter', Space: 'Space' },
      });
}

/** The default key of `id` as the platform writes it (menus and hints show only this one). */
export function shortcutLabel(id: ShortcutId, platform: HotkeyPlatform = PLATFORM): string {
  return keyLabel(shortcutKeys(id, platform)[0]!, platform);
}

/** Every key of `id` as the platform writes it, the default first (the shortcut list). */
export function shortcutLabels(id: ShortcutId, platform: HotkeyPlatform = PLATFORM): string[] {
  return shortcutKeys(id, platform).map((key) => keyLabel(key, platform));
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
