import { createContext, useContext } from 'react';

/**
 * The element in the studio's right column that the open section renders its margin into
 * (a portal), or `null` while the column shows something else or is closed. The sheet owns the
 * comment data and the text geometry; the column only provides the slot.
 */
export const MarginHostContext = createContext<HTMLElement | null>(null);

export function useMarginHost(): HTMLElement | null {
  return useContext(MarginHostContext);
}

/**
 * The start of the right column's header row (issue #504): the margin puts its own controls there
 * (the card filter, its actions), on the same row as the column's close button. `null` outside the
 * studio (the margin then draws its controls at its own top).
 */
export const MarginHeaderHostContext = createContext<HTMLElement | null>(null);

export function useMarginHeaderHost(): HTMLElement | null {
  return useContext(MarginHeaderHostContext);
}
