import { toast } from 'sonner';

import { BINDINGS, shortcutLabel } from '@/features/commands/bindings';
import { isShortcutId } from '@/features/commands/keys';
import type { Command } from '@/features/commands/registry';

import { FORMAT_IDS, HEADING_IDS, type FormatId, type FormatTarget } from './format-ids';

/** The names of the formatting commands without a key (the others take their key's title). */
const TITLES: Partial<Record<FormatId, string>> = {
  'editor.math': 'Inline formula',
  'editor.displayMath': 'Display formula',
  'editor.table': 'Table',
};

const KEYWORDS: Partial<Record<FormatId, readonly string[]>> = {
  'editor.bold': ['strong'],
  'editor.italic': ['emphasis'],
  'editor.link': ['url'],
  'editor.paragraph': ['text', 'normal'],
  'editor.bulletList': ['unordered'],
  'editor.quote': ['blockquote'],
  'editor.cite': ['reference', 'source', 'bibliography'],
  'editor.math': ['equation', 'latex', 'tex', 'math'],
  'editor.displayMath': ['equation', 'latex', 'tex', 'math', 'block'],
  'editor.table': ['grid', 'rows', 'columns'],
};

export function formatTitle(id: FormatId): string {
  return TITLES[id] ?? (isShortcutId(id) ? BINDINGS[id].title : id);
}

/** The default key of `id` as the platform writes it, or null when it has none. */
export function formatShortcut(id: FormatId): string | null {
  return isShortcutId(id) ? shortcutLabel(id) : null;
}

/** Why `id` does nothing at the selection, when nothing more specific is known. */
export function notHereReason(id: FormatId): string {
  if (id === 'editor.undo') return 'Nothing to undo.';
  if (id === 'editor.redo') return 'Nothing to redo.';
  return `${formatTitle(id)} does not apply here.`;
}

/**
 * The formatting commands as the command palette lists them (issue #289, #487): each runs the
 * open view's own command, the one its key and its toolbar button run. `disabledReason` is why the
 * section cannot be formatted at all now; headings the section cannot have are left out.
 */
export function formatPaletteCommands(
  target: FormatTarget | null,
  disabledReason: string | undefined,
  headingCount: number,
  reasons: Partial<Record<FormatId, string>> = {},
): Command[] {
  return FORMAT_IDS.filter((id) => {
    const n = (HEADING_IDS as readonly string[]).indexOf(id);
    return n < 0 || n < headingCount;
  }).map((id) => ({
    id,
    title: formatTitle(id),
    group: 'Editor',
    keywords: [...(KEYWORDS[id] ?? []), ...(id.startsWith('editor.heading') ? ['title'] : [])],
    disabledReason: disabledReason ?? reasons[id],
    run: () => {
      // A command that does nothing where the caret is (a heading in a list) says so instead of
      // closing the palette silently.
      if (target && !target.run(id)) toast.message(notHereReason(id));
    },
  }));
}
