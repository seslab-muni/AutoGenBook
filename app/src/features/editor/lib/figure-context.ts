import { createContext } from 'react';

import type { FigureEnvironment } from '@/features/editor/hooks/use-figures';

/** The figures of the project whose sections are shown (`useFigureEnvironment`); see `figure-view.tsx`. */
export const FiguresContext = createContext<FigureEnvironment | null>(null);

/** Provided by the editable Write view around a figure atom: its caption is edited in place. */
export const FigureEditContext = createContext<{
  editCaption: (anchor: HTMLElement) => void;
  /** The atom repeats an earlier placement of its figure in the section: it is not printed. */
  repeated: boolean;
} | null>(null);

export function figureElementId(key: string): string {
  return `figure-${key}`;
}
