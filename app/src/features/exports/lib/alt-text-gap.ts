import type { PlacedFigure } from '@/api/types';

/** A section that places a picture whose alt text nobody confirmed. */
export interface GapSection {
  nodeId: string;
  /** As the outline shows it ("2.1"). */
  number: string;
  title: string;
}

/**
 * Issue #480: the pictures an export prints with their caption as the alternative text - placed,
 * not a rebuilt table, its alt text a draft or none (only a confirmed one is exported, A.16).
 */
export interface AltTextGap {
  /** In book order, each once. */
  sections: GapSection[];
  figures: number;
  /** The first such picture (the Figures dialog opens on it). */
  firstKey: string;
}

/** The gap in the placed figures (`GET .../figures/placed`, book order); null when there is none. */
export function altTextGap(items: readonly PlacedFigure[]): AltTextGap | null {
  const pictures = items.filter((f) => !f.isTable && f.altState !== 'confirmed');
  const first = pictures[0];
  if (first === undefined) return null;
  const sections = new Map<string, GapSection>();
  for (const f of pictures) {
    if (!sections.has(f.nodeId)) {
      sections.set(f.nodeId, { nodeId: f.nodeId, number: f.sectionNumber, title: f.sectionTitle });
    }
  }
  return { sections: [...sections.values()], figures: pictures.length, firstKey: first.key };
}

/** More sections than this: the first ones and "N more" (the full list is in `full`). */
export const MAX_SECTIONS_SHOWN = 6;

/** "a", "a and b", "a, b and c". */
function listed(words: readonly string[]): string {
  if (words.length <= 1) return words[0] ?? '';
  return `${words.slice(0, -1).join(', ')} and ${words[words.length - 1]}`;
}

/**
 * The warning's words: `shown` names the sections by number (the first ones of a long list),
 * `full` names every one with its title (the tooltip and what a screen reader reads).
 */
export function altTextWarning(gap: AltTextGap): { shown: string; full: string } {
  const numbers = gap.sections.map((s) => s.number);
  const shownNumbers =
    numbers.length > MAX_SECTIONS_SHOWN
      ? [
          ...numbers.slice(0, MAX_SECTIONS_SHOWN - 1),
          `${numbers.length - (MAX_SECTIONS_SHOWN - 1)} more`,
        ]
      : numbers;
  const named = gap.sections.map((s) => (s.title ? `${s.number} “${s.title}”` : s.number));
  const noun = gap.sections.length === 1 ? 'section' : 'sections';
  const count = gap.figures === 1 ? '1 figure' : `${gap.figures} figures`;
  const outcome =
    gap.figures === 1
      ? 'This figure is exported with its caption as the alternative text.'
      : 'These figures are exported with their captions as the alternative text.';
  return {
    shown: `Alt text not confirmed in ${noun} ${listed(shownNumbers)} (${count}). ${outcome}`,
    full: `Alt text not confirmed in ${noun} ${listed(named)} (${count}). ${outcome}`,
  };
}
