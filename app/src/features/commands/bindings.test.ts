import { validateHotkey } from '@tanstack/hotkeys';
import { describe, expect, it } from 'vitest';

import {
  BINDINGS,
  editorKeyName,
  editorKeys,
  isShortcutId,
  matchesShortcut,
  shortcutKeys,
  shortcutAria,
  shortcutLabel,
  shortcutLabels,
  type ShortcutId,
  type ShortcutPlace,
} from './bindings';

const ids = Object.keys(BINDINGS) as ShortcutId[];

function key(init: KeyboardEventInit): KeyboardEvent {
  return new KeyboardEvent('keydown', init);
}

describe('the table of key bindings', () => {
  it('holds only keys TanStack Hotkeys accepts', () => {
    for (const id of ids) {
      for (const hotkey of new Set([...shortcutKeys(id, 'linux'), ...shortcutKeys(id, 'mac')])) {
        expect(validateHotkey(hotkey as string), `${id}: ${String(hotkey)}`).toMatchObject({
          valid: true,
          warnings: [],
        });
      }
    }
  });

  it('never gives one key two meanings where both are listened for', () => {
    // `app` keys work everywhere; the pane's keys are listened for around both editors.
    const overlap = (a: ShortcutPlace, b: ShortcutPlace) =>
      a === b ||
      a === 'app' ||
      b === 'app' ||
      (a === 'pane' && (b === 'write' || b === 'source')) ||
      (b === 'pane' && (a === 'write' || a === 'source'));
    for (const platform of ['linux', 'mac'] as const) {
      const entries = ids.flatMap((id) =>
        (BINDINGS[id].where as readonly ShortcutPlace[]).flatMap((place) =>
          shortcutKeys(id, platform).map((hotkey) => ({ id, place, hotkey: String(hotkey) })),
        ),
      );
      for (const a of entries) {
        for (const b of entries) {
          if (a.id === b.id || a.hotkey !== b.hotkey || !overlap(a.place, b.place)) continue;
          expect.fail(`${platform}: ${a.hotkey} is bound to ${a.id} and ${b.id}`);
        }
      }
    }
  });

  it('has no Ctrl+Alt default on Windows and Linux (AltGr there); the old keys stay as secondary', () => {
    for (const platform of ['windows', 'linux'] as const) {
      for (const id of ids) {
        const primary = String(shortcutKeys(id, platform)[0]);
        const parts = primary.split('+');
        expect(
          parts.includes('Alt') && (parts.includes('Mod') || parts.includes('Control')),
          `${id}: ${primary}`,
        ).toBe(false);
      }
    }
    expect(shortcutKeys('editor.cite', 'windows')).toEqual(['Mod+Shift+B', 'Mod+Alt+K']);
    expect(shortcutKeys('editor.heading2', 'linux')).toEqual(['Mod+Shift+2', 'Mod+Alt+2']);
    expect(shortcutKeys('selection.comment', 'windows')).toEqual(['Mod+Shift+M', 'Mod+Alt+[KeyM]']);
    expect(shortcutKeys('selection.prompt', 'windows')).toEqual([
      'Mod+Shift+Space',
      'Mod+Alt+[KeyP]',
    ]);
  });

  it('gives a Mac ⌘⌥ for the headings: macOS keeps ⌘⇧3, ⌘⇧4 and ⌘⇧5 for screenshots', () => {
    for (const n of [0, 1, 2, 3, 4, 5, 6]) {
      const id = (n === 0 ? 'editor.paragraph' : `editor.heading${n}`) as ShortcutId;
      expect(shortcutKeys(id, 'mac')).toEqual([`Mod+Alt+${n}`]);
    }
    expect(shortcutLabel('editor.heading3', 'mac')).toBe('⌥⌘3');
  });

  it('writes every key of the editors in their keymap notation', () => {
    const editorIds = ids.filter((id) =>
      (BINDINGS[id].where as readonly ShortcutPlace[]).some(
        (place) => place === 'write' || place === 'source',
      ),
    );
    expect(editorIds.length).toBeGreaterThan(0);
    for (const id of editorIds) expect(() => editorKeys(id)).not.toThrow();
    expect(editorKeys('editor.redo')).toEqual(['Mod-Shift-z', 'Mod-y']);
    expect(editorKeys('editor.heading3')).toEqual(['Mod-Shift-3', 'Mod-Alt-3']);
    expect(editorKeys('editor.cite')).toEqual(['Mod-Shift-b', 'Mod-Alt-k']);
    expect(editorKeys('editor.orderedList')).toEqual(['Mod-Shift-7']);
    expect(editorKeyName('Alt+ArrowUp')).toBe('Alt-ArrowUp');
    expect(() => editorKeyName('Mod+Alt+[KeyM]')).toThrow(/physical/);
  });

  it('names a known id', () => {
    expect(isShortcutId('editor.save')).toBe(true);
    expect(isShortcutId('outline.addChild')).toBe(false);
    expect(isShortcutId('toString')).toBe(false);
  });
});

describe('shortcut hints', () => {
  it('are written as the platform writes them', () => {
    expect(shortcutLabel('editor.cite', 'windows')).toBe('Ctrl+Shift+B');
    expect(shortcutLabel('editor.cite', 'linux')).toBe('Ctrl+Shift+B');
    expect(shortcutLabel('editor.cite', 'mac')).toBe('⇧⌘B');
    expect(shortcutLabel('editor.heading1', 'windows')).toBe('Ctrl+Shift+1');
    expect(shortcutLabel('selection.prompt', 'linux')).toBe('Ctrl+Shift+Space');
    expect(shortcutLabels('editor.cite', 'linux')).toEqual(['Ctrl+Shift+B', 'Ctrl+Alt+K']);
    expect(shortcutLabel('outline.redo', 'mac')).toBe('⇧⌘Z');
    expect(shortcutLabel('outline.delete', 'windows')).toBe('Del');
    expect(shortcutLabel('outline.brief', 'linux')).toBe('Alt+Enter');
    expect(shortcutLabel('outline.moveUp', 'linux')).toBe('Alt+↑');
    expect(shortcutLabel('composer.send', 'windows')).toBe('Ctrl+Enter');
    expect(shortcutLabel('selection.comment', 'linux')).toBe('Ctrl+Shift+M');
  });

  it('list every key for assistive technology', () => {
    expect(shortcutAria('selection.comment', 'windows')).toBe('Control+Shift+M Control+Alt+M');
    expect(shortcutAria('selection.comment', 'mac')).toBe('Shift+Meta+M Control+Alt+M Alt+Meta+M');
    expect(shortcutLabel('selection.comment', 'mac')).toBe('⇧⌘M');
    expect(shortcutAria('outline.redo', 'linux')).toBe('Control+Shift+Z Control+Y');
  });
});

describe('matching a key press', () => {
  it('takes Mod as Ctrl, or ⌘ on a Mac', () => {
    expect(
      matchesShortcut(key({ key: 'z', code: 'KeyZ', ctrlKey: true }), 'outline.undo', 'windows'),
    ).toBe(true);
    expect(
      matchesShortcut(key({ key: 'z', code: 'KeyZ', metaKey: true }), 'outline.undo', 'mac'),
    ).toBe(true);
    expect(
      matchesShortcut(key({ key: 'z', code: 'KeyZ', metaKey: true }), 'outline.undo', 'windows'),
    ).toBe(false);
    expect(
      matchesShortcut(
        key({ key: 'Z', code: 'KeyZ', ctrlKey: true, shiftKey: true }),
        'outline.undo',
        'linux',
      ),
    ).toBe(false);
  });

  it('matches every key of a command, with exactly its modifiers', () => {
    const ctrlY = key({ key: 'y', code: 'KeyY', ctrlKey: true });
    const ctrlShiftZ = key({ key: 'Z', code: 'KeyZ', ctrlKey: true, shiftKey: true });
    expect(matchesShortcut(ctrlY, 'outline.redo', 'linux')).toBe(true);
    expect(matchesShortcut(ctrlShiftZ, 'outline.redo', 'linux')).toBe(true);
    expect(matchesShortcut(key({ key: 'Enter', altKey: true }), 'outline.rename', 'linux')).toBe(
      false,
    );
    expect(matchesShortcut(key({ key: 'Enter', altKey: true }), 'outline.brief', 'linux')).toBe(
      true,
    );
  });

  it('takes the character a layout types (Czech QWERTZ: Z where US has Y)', () => {
    expect(
      matchesShortcut(key({ key: 'z', code: 'KeyY', ctrlKey: true }), 'outline.undo', 'windows'),
    ).toBe(true);
    expect(
      matchesShortcut(key({ key: 'y', code: 'KeyZ', ctrlKey: true }), 'outline.undo', 'windows'),
    ).toBe(false);
  });

  it("falls back to the key's place where a layout types no Latin letter", () => {
    expect(
      matchesShortcut(key({ key: 'я', code: 'KeyZ', ctrlKey: true }), 'outline.undo', 'windows'),
    ).toBe(true);
  });

  it('takes a physical binding by its place, whatever Option types on a Mac', () => {
    expect(
      matchesShortcut(
        key({ key: 'µ', code: 'KeyM', metaKey: true, altKey: true }),
        'selection.comment',
        'mac',
      ),
    ).toBe(true);
  });

  it('on a Mac takes Ctrl too where the app always did (Ctrl+Z in the outline, Ctrl+Enter, Ctrl+Alt+M)', () => {
    const ctrlZ = key({ key: 'z', code: 'KeyZ', ctrlKey: true });
    expect(matchesShortcut(ctrlZ, 'outline.undo', 'mac')).toBe(true);
    expect(matchesShortcut(key({ key: 'Enter', ctrlKey: true }), 'composer.send', 'mac')).toBe(
      true,
    );
    expect(
      matchesShortcut(
        key({ key: 'µ', code: 'KeyM', ctrlKey: true, altKey: true }),
        'selection.comment',
        'mac',
      ),
    ).toBe(true);
    // Not twice elsewhere: Ctrl is Mod there already.
    expect(shortcutKeys('selection.comment', 'windows')).toEqual(['Mod+Shift+M', 'Mod+Alt+[KeyM]']);
  });

  it('lets a character AltGr types through (Windows: AltGr is Ctrl+Alt)', () => {
    const altGr = key({ key: 'ł', code: 'KeyK', ctrlKey: true, altKey: true });
    Object.defineProperty(altGr, 'getModifierState', {
      value: (name: string) => name === 'AltGraph',
    });
    expect(matchesShortcut(altGr, 'editor.cite', 'windows')).toBe(false);
  });

  it('opens the palette with Ctrl+Shift+P or F1 (commands) and Ctrl+P (go-to), nothing else', () => {
    const ctrlShiftP = key({ key: 'P', code: 'KeyP', ctrlKey: true, shiftKey: true });
    expect(matchesShortcut(ctrlShiftP, 'palette.commands', 'windows')).toBe(true);
    expect(matchesShortcut(ctrlShiftP, 'palette.goto', 'windows')).toBe(false);
    expect(matchesShortcut(key({ key: 'F1', code: 'F1' }), 'palette.commands', 'linux')).toBe(true);
    expect(
      matchesShortcut(key({ key: 'F1', code: 'F1', ctrlKey: true }), 'palette.commands', 'linux'),
    ).toBe(false);
    expect(
      matchesShortcut(key({ key: 'p', code: 'KeyP', metaKey: true }), 'palette.goto', 'mac'),
    ).toBe(true);
    expect(
      matchesShortcut(
        key({ key: 'p', code: 'KeyP', ctrlKey: true, altKey: true }),
        'palette.goto',
        'windows',
      ),
    ).toBe(false);
  });
});
