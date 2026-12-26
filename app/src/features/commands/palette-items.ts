import type { OutlineNode, Project, ProjectSummary } from '@/api/types';
import { findFolded, fold, fuzzyMatch, includesFolded, type Range } from '@/lib/text-match';

import { BINDINGS, type Binding, type ShortcutId, type ShortcutPlace } from './keys';
import type { Command, CommandChoice } from './registry';

/** One row of the palette: what it stands for, and the parts of its label the query matched. */
export interface Ranked<T> {
  item: T;
  ranges: Range[];
}

/** What a command row shows and is found by: `Group: Title`. */
export function commandLabel(command: Pick<Command, 'group' | 'title'>): string {
  return `${command.group}: ${command.title}`;
}

function byRecency(recent: readonly string[]) {
  return (id: string) => {
    const index = recent.indexOf(id);
    return index < 0 ? recent.length : index;
  };
}

/**
 * Commands for `query`: with none, the recently run first, then the rest by label; else the matches
 * best first (a recently run one first among equals). Keywords find a command too.
 */
export function rankCommands(
  commands: readonly Command[],
  query: string,
  recent: readonly string[],
): Ranked<Command>[] {
  const recency = byRecency(recent);
  if (!query.trim()) {
    return [...commands]
      .sort(
        (a, b) => recency(a.id) - recency(b.id) || commandLabel(a).localeCompare(commandLabel(b)),
      )
      .map((item) => ({ item, ranges: [] }));
  }
  const matched: { item: Command; ranges: Range[]; score: number }[] = [];
  for (const command of commands) {
    const label = commandLabel(command);
    const onLabel = fuzzyMatch(query, label);
    const onKeywords = (command.keywords ?? [])
      .map((keyword) => fuzzyMatch(query, keyword))
      .reduce<number | null>(
        (best, match) => (match && (best === null || match.score > best) ? match.score : best),
        null,
      );
    if (!onLabel && onKeywords === null) continue;
    const score = Math.max(onLabel?.score ?? -Infinity, (onKeywords ?? -Infinity) - 1);
    matched.push({ item: command, ranges: onLabel?.ranges ?? [], score });
  }
  return matched
    .sort((a, b) => b.score - a.score || recency(a.item.id) - recency(b.item.id))
    .map(({ item, ranges }) => ({ item, ranges }));
}

/** The choices of a two-step command for `query`, in their own order with none. */
export function rankChoices(
  choices: readonly CommandChoice[],
  query: string,
): Ranked<CommandChoice>[] {
  if (!query.trim()) return choices.map((item) => ({ item, ranges: [] }));
  return choices
    .map((item) => ({ item, match: fuzzyMatch(query, item.title) }))
    .filter(
      (entry): entry is { item: CommandChoice; match: NonNullable<typeof entry.match> } =>
        entry.match !== null,
    )
    .sort((a, b) => b.match.score - a.match.score)
    .map(({ item, match }) => ({ item, ranges: match.ranges }));
}

const SECTION_NUMBER = /^\d+(\.\d+)*\.?$/;

/**
 * Sections for `query`. A section number ("2.3") goes to that section first, then the sections under
 * it; anything else matches titles, fuzzily and without accents ("uvod" finds "Úvod"). With no query:
 * the recently visited sections, then the book in order.
 */
export function rankSections(
  nodes: readonly OutlineNode[],
  query: string,
  recent: readonly string[],
): Ranked<OutlineNode>[] {
  const trimmed = query.trim();
  if (!trimmed) {
    const recency = byRecency(recent);
    const visited = nodes
      .filter((node) => recent.includes(node.id))
      .sort((a, b) => recency(a.id) - recency(b.id));
    return [...visited, ...nodes.filter((node) => !recent.includes(node.id))].map((item) => ({
      item,
      ranges: [],
    }));
  }
  const ranked: { item: OutlineNode; ranges: Range[]; score: number }[] = [];
  const number = SECTION_NUMBER.test(trimmed) ? trimmed.replace(/\.$/, '') : null;
  for (const node of nodes) {
    if (number !== null) {
      if (node.sectionNumber === number) {
        ranked.push({ item: node, ranges: [], score: 10_000 });
        continue;
      }
      if (node.sectionNumber.startsWith(`${number}.`)) {
        ranked.push({ item: node, ranges: [], score: 5_000 - node.sectionNumber.length });
        continue;
      }
    }
    const match = fuzzyMatch(trimmed, node.title);
    if (match) ranked.push({ item: node, ranges: match.ranges, score: match.score });
  }
  return ranked.sort((a, b) => b.score - a.score).map(({ item, ranges }) => ({ item, ranges }));
}

/** What a project row needs: the title, and what else it is found by (all optional but the title). */
export type PaletteProject = Pick<Project, 'id' | 'title'> &
  Partial<Pick<ProjectSummary, 'subtitle' | 'topic' | 'authors' | 'ownerName'>>;

/** A project row: the title's matched ranges, and the owner name's (its second line). */
export interface RankedProject<P> extends Ranked<P> {
  ownerRanges: Range[];
}

/** Where `text` contains each of `words` (folded), merged, in order. */
function wordRanges(text: string, words: readonly string[]): Range[] {
  const found = words
    .map((word) => findFolded(text, word))
    .filter((range): range is Range => range !== null)
    .sort((a, b) => a[0] - b[0]);
  const merged: [number, number][] = [];
  for (const [start, end] of found) {
    const last = merged.at(-1);
    if (last && start <= last[1]) last[1] = Math.max(last[1], end);
    else merged.push([start, end]);
  }
  return merged;
}

/**
 * Projects for `query`, the open one left out; with no query, as listed (newest first). The title
 * matches fuzzily, and those come first, best first; then, as listed, the projects with every word
 * of the query in the title (fuzzily too), subtitle, topic, an author or the owner's name (the hub's
 * filter that this replaced). Case- and diacritic-insensitive throughout ("novak" finds "Novák").
 */
export function rankProjects<P extends PaletteProject>(
  projects: readonly P[],
  query: string,
  currentId: string | null,
): RankedProject<P>[] {
  const others = projects.filter((project) => project.id !== currentId);
  // Folded first: a query of nothing but accents is no query.
  const words = fold(query).split(/\s+/).filter(Boolean);
  if (words.length === 0) return others.map((item) => ({ item, ranges: [], ownerRanges: [] }));
  const onTitle: { row: RankedProject<P>; score: number }[] = [];
  const elsewhere: RankedProject<P>[] = [];
  for (const item of others) {
    const owner = item.ownerName ?? '';
    const ownerRanges = wordRanges(owner, words);
    const match = fuzzyMatch(query, item.title);
    if (match) {
      onTitle.push({ row: { item, ranges: match.ranges, ownerRanges }, score: match.score });
      continue;
    }
    const fields = [
      item.title,
      item.subtitle ?? '',
      item.topic ?? '',
      ...(item.authors ?? []),
      owner,
    ];
    const found = (word: string) =>
      fuzzyMatch(word, item.title) !== null || fields.some((field) => includesFolded(field, word));
    if (words.every(found)) {
      elsewhere.push({ item, ranges: wordRanges(item.title, words), ownerRanges });
    }
  }
  return [...onTitle.sort((a, b) => b.score - a.score).map(({ row }) => row), ...elsewhere];
}

/** Where a shortcut works, as the shortcut list groups them. */
export const PLACE_TITLES: Record<ShortcutPlace, string> = {
  app: 'Anywhere',
  outline: 'Outline',
  write: 'Write view',
  source: 'Source view',
  pane: 'Selected text in either view',
  composer: 'Comment and prompt boxes',
};

export interface ShortcutRow {
  id: ShortcutId;
  title: string;
  /** Every key on the platform as it writes them, the default first. */
  keys: string[];
  ranges: Range[];
}

/**
 * The shortcut list: every binding of the table, grouped by where it works (a binding of two places
 * is in both), each with all its keys. A query matches the title, the place or a key ("ctrl+shift").
 */
export function shortcutGroups(
  query: string,
  labels: (id: ShortcutId) => string[],
  /** The keys spelled out (`Shift+Meta+B`), so "cmd shift" finds ⇧⌘B on a Mac. */
  spelled: (id: ShortcutId) => string = () => '',
): { place: ShortcutPlace; title: string; rows: ShortcutRow[] }[] {
  const ids = Object.keys(BINDINGS) as ShortcutId[];
  return (Object.keys(PLACE_TITLES) as ShortcutPlace[])
    .map((place) => {
      const rows: ShortcutRow[] = [];
      for (const id of ids) {
        const binding: Binding = BINDINGS[id];
        if (!binding.where.includes(place)) continue;
        const keys = labels(id);
        const onTitle = fuzzyMatch(query, binding.title);
        const elsewhere =
          onTitle ??
          fuzzyMatch(query, PLACE_TITLES[place]) ??
          keys.map((key) => fuzzyMatch(query, key)).find((match) => match !== null) ??
          fuzzyMatch(
            query,
            spelled(id).replaceAll('Meta', 'Cmd Command').replaceAll('Alt', 'Alt Option'),
          ) ??
          null;
        if (!elsewhere) continue;
        rows.push({ id, title: binding.title, keys, ranges: onTitle?.ranges ?? [] });
      }
      return { place, title: PLACE_TITLES[place], rows };
    })
    .filter((group) => group.rows.length > 0);
}
