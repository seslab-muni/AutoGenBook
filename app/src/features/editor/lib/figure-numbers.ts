import type { Root } from 'mdast';
import remarkGfm from 'remark-gfm';
import remarkMath from 'remark-math';
import remarkParse from 'remark-parse';
import { unified } from 'unified';

import type { OutlineNode } from '@/api/types';
import { figureKeyOfUrl } from '@/features/editor/lib/figures';
import { loneFigureImage } from '@/features/editor/lib/remark-plugins';
import { buildTree, flattenTree } from '@/features/outline/model';

export interface Placement {
  key: string;
  /** The caption written in the placement. */
  caption: string;
}

const processor = unified().use(remarkParse).use(remarkGfm).use(remarkMath);
const CACHE_LIMIT = 500;
const cache = new Map<string, Placement[]>();

/**
 * The figure placements of a section, in order: top-level paragraphs that are one `fig:` image
 * (what the preview and the Write view draw as figures; the engine moves every placement into a
 * paragraph of its own before storing, so anything else is a hand edit, drawn as a small inline
 * picture and never numbered). Cached per text: the book's other sections are read once.
 */
export function placementsOf(markdown: string): Placement[] {
  if (!markdown.includes('](fig:')) return [];
  const cached = cache.get(markdown);
  if (cached) return cached;
  const tree = processor.parse(markdown) as Root;
  const placements: Placement[] = [];
  for (const child of tree.children) {
    if (child.type !== 'paragraph') continue;
    const image = loneFigureImage(child);
    const key = image ? figureKeyOfUrl(image.url) : null;
    if (image && key) placements.push({ key, caption: image.alt ?? '' });
  }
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
 * will not be printed (unknown, set aside) gets no number. `text(node)` is the section's Markdown
 * (the editor passes its draft for the open section).
 */
export function numberFigures(
  flat: readonly OutlineNode[],
  text: (node: OutlineNode) => string,
  printable: (key: string) => boolean,
): BookFigures {
  const numbers = new Map<string, string>();
  const placedIn = new Map<string, string>();
  buildTree(flat).forEach((chapter, index) => {
    let count = 0;
    for (const node of flattenTree([chapter])) {
      for (const { key } of placementsOf(text(node))) {
        if (numbers.has(key) || !printable(key)) continue;
        count += 1;
        numbers.set(key, `${index + 1}.${count}`);
        placedIn.set(key, node.id);
      }
    }
  });
  return { numbers, placedIn };
}
