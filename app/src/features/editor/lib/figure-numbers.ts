import type { OutlineNode } from '@/api/types';
import { buildTree, flattenTree } from '@/features/outline/model';

export interface Placement {
  key: string;
  /** The caption written in the placement. */
  caption: string;
}

/** The engine's `PLACEMENT_RE` (`engine/figures/markers.py`). */
const PLACEMENT = /!\[((?:[^[\]\n]|\[[^[\]\n]*\])*)\]\(fig:([A-Za-z0-9_]+)\)/g;
const CACHE_LIMIT = 500;
const cache = new Map<string, Placement[]>();

/**
 * The figure placements of a section, in order, found as the engine's assembly finds them
 * (`FigureRenderer.number_sections`: every `![..](fig:<key>)` in the raw text, wherever it sits),
 * so the numbers here match the book's even after a hand edit. The views draw only a top-level
 * paragraph of its own as a figure (the engine stores every placement so); anything else is drawn
 * as a small inline picture. Cached per text: the book's other sections are read once.
 */
export function placementsOf(markdown: string): Placement[] {
  if (!markdown.includes('](fig:')) return [];
  const cached = cache.get(markdown);
  if (cached) return cached;
  const placements = [...markdown.matchAll(PLACEMENT)].map((match) => ({
    key: match[2]!,
    caption: match[1]!,
  }));
  if (cache.size >= CACHE_LIMIT) cache.delete(cache.keys().next().value!);
  cache.set(markdown, placements);
  return placements;
}

export interface BookFigures {
  /** Figure key -> its number in the book ("3.2"). */
  numbers: Map<string, string>;
  /** Figure key -> the outline node whose placement of it is printed (the first one). */
  placedIn: Map<string, string>;
}

/**
 * Figure numbers for the whole book, as the assembly prints them (`engine/assemble/figures.py`):
 * per chapter ("3.2"), the chapter being the top-level outline node, counted in document order; a
 * figure placed twice is printed (and numbered) once, at its first placement, and a figure that
 * will not be printed (unknown, set aside) gets no number. Rebuilt tables (`isTable`) are counted
 * on their own ("Tabulka 1.1" next to "Obrázek 1.1"). `text(node)` is the section's Markdown
 * (the editor passes its draft for the open section).
 */
export function numberFigures(
  flat: readonly OutlineNode[],
  text: (node: OutlineNode) => string,
  printable: (key: string) => boolean,
  isTable: (key: string) => boolean = () => false,
): BookFigures {
  const numbers = new Map<string, string>();
  const placedIn = new Map<string, string>();
  buildTree(flat).forEach((chapter, index) => {
    const counts = { figure: 0, table: 0 };
    for (const node of flattenTree([chapter])) {
      for (const { key } of placementsOf(text(node))) {
        if (numbers.has(key) || !printable(key)) continue;
        const kind = isTable(key) ? 'table' : 'figure';
        counts[kind] += 1;
        numbers.set(key, `${index + 1}.${counts[kind]}`);
        placedIn.set(key, node.id);
      }
    }
  });
  return { numbers, placedIn };
}
