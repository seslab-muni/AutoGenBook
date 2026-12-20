import { useDeferredValue, useMemo, useState } from 'react';
import { useQuery } from '@tanstack/react-query';

import { figures as figureQueries } from '@/api/queries/figures';
import { projects as projectQueries } from '@/api/queries/projects';
import { useAllPages } from '@/api/queries/use-all-pages';
import type { OutlineNode, Source, SourceFigure } from '@/api/types';
import { useProjectSources } from '@/features/editor/hooks/use-project-sources';
import { numberFigures } from '@/features/editor/lib/figure-numbers';
import {
  documentLanguage,
  figureWords,
  isRebuiltTable,
  type FigureWords,
} from '@/features/editor/lib/figures';

/** What the figure renderers of a project's sections need (`FiguresContext`). */
export interface FigureEnvironment {
  projectId: string;
  /** The book language's words ("Obrázek", "obr.", "Zdroj:"). */
  words: FigureWords;
  /** Figure key -> its number in the book ("3.2"); figures that will not be printed have none. */
  numbers: ReadonlyMap<string, string>;
  /** The section shown, and figure key -> the section whose placement of it is printed. */
  nodeId: string;
  placedIn: ReadonlyMap<string, string>;
  /** The project's kept figures, by key. */
  figures: ReadonlyMap<string, SourceFigure>;
  sources: ReadonlyMap<string, Source>;
  /** True until the figures are known: a figure missing from `figures` may still arrive. */
  loading: boolean;
}

/** The project's kept figures (every page), by key. */
export function useProjectFigures(projectId: string) {
  const pages = useAllPages(figureQueries.search(projectId), (params) =>
    figureQueries.search(projectId, params),
  );
  const byKey = useMemo(
    () => new Map(pages.items.map((figure) => [figure.key, figure] as const)),
    [pages.items],
  );
  return { figures: byKey, loading: pages.loading };
}

/**
 * The figure environment of the section `nodeId` being edited: numbers are counted over the whole
 * book with `draft` standing in for that section's saved text, so a figure placed or removed
 * renumbers the rest at once (a frame behind the typing).
 */
export function useFigureEnvironment(
  projectId: string,
  flat: readonly OutlineNode[],
  nodeId: string,
  draft: string,
): FigureEnvironment {
  const { data: project } = useQuery(projectQueries.detail(projectId));
  const { figures, loading } = useProjectFigures(projectId);
  const { sources } = useProjectSources(projectId);
  const deferredDraft = useDeferredValue(draft);

  const language = useMemo(() => documentLanguage(project, flat), [project, flat]);
  const words = useMemo(() => figureWords(language), [language]);
  const sourcesById = useMemo(
    () => new Map(sources.map((source) => [source.id, source] as const)),
    [sources],
  );
  const book = useMemo(
    () =>
      numberFigures(
        flat,
        (node) => (node.id === nodeId ? deferredDraft : node.contentMarkdown),
        (key) => figures.has(key),
        (key) => isRebuiltTable(figures.get(key)),
      ),
    [flat, nodeId, deferredDraft, figures],
  );
  // Typing rarely renumbers anything: the same numbers keep their identity, so the figures on
  // the page are not drawn again on every keystroke.
  const [numbers, setNumbers] = useState(book.numbers);
  if (numbers !== book.numbers && !sameEntries(numbers, book.numbers)) setNumbers(book.numbers);
  const [placedIn, setPlacedIn] = useState(book.placedIn);
  if (placedIn !== book.placedIn && !sameEntries(placedIn, book.placedIn)) {
    setPlacedIn(book.placedIn);
  }

  return useMemo(
    () => ({
      projectId,
      words,
      numbers,
      nodeId,
      placedIn,
      figures,
      sources: sourcesById,
      loading,
    }),
    [projectId, words, numbers, nodeId, placedIn, figures, sourcesById, loading],
  );
}

function sameEntries(a: ReadonlyMap<string, string>, b: ReadonlyMap<string, string>): boolean {
  if (a.size !== b.size) return false;
  for (const [key, value] of a) if (b.get(key) !== value) return false;
  return true;
}
