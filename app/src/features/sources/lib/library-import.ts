import type { BibStatus, CslItem, LibraryPreviewEntry } from '@/api/types';

/** The target of an entry that is no source yet. */
export const NO_FILE = 'no-file';

/** What the author decided for one entry: whether to import it, and where to. */
export interface LibraryChoice {
  apply: boolean;
  /** A source id, or `NO_FILE`. */
  target: string;
  /** The target's record status as the dialog showed it (the server refuses a changed one). */
  expectedStatus?: BibStatus;
}

function canonical(value: unknown): string {
  if (Array.isArray(value)) return `[${value.map(canonical).join(',')}]`;
  if (value && typeof value === 'object') {
    const entries = Object.entries(value as Record<string, unknown>)
      .filter(([, v]) => v !== undefined && v !== null)
      .sort(([x], [y]) => x.localeCompare(y));
    return `{${entries.map(([k, v]) => `${JSON.stringify(k)}:${canonical(v)}`).join(',')}}`;
  }
  return JSON.stringify(value);
}

/** Whether two records say something different (the citation key `id` aside). */
export function recordsDiffer(a: CslItem, b: CslItem | null | undefined): boolean {
  if (!b) return true;
  return canonical({ ...a, id: null }) !== canonical({ ...b, id: null });
}

/**
 * The ticks the dialog opens with: a sure match that fills an empty or unconfirmed record is
 * imported; a doubtful match, or one that would replace a verified or confirmed record, waits for
 * the author; an entry no source is goes to "no file yet" unless it is listed there already.
 */
export function initialChoices(
  entries: readonly LibraryPreviewEntry[],
): Record<number, LibraryChoice> {
  const choices: Record<number, LibraryChoice> = {};
  for (const entry of entries) {
    if (entry.match && entry.source) {
      const empty = entry.source.bibStatus === 'missing' || entry.source.bibStatus === 'suggested';
      const differs = recordsDiffer(entry.record, entry.source.bibRecord);
      choices[entry.index] = {
        target: entry.match.sourceId,
        apply: entry.match.sure && empty && differs,
        expectedStatus: entry.source.bibStatus,
      };
    } else {
      choices[entry.index] = { target: NO_FILE, apply: !entry.listedEntryId };
    }
  }
  return choices;
}
