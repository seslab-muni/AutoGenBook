import { useRouterState } from '@tanstack/react-router';
import { lazy, Suspense, useEffect, useState } from 'react';

import { matchesShortcut } from './keys';
import { COMMANDS_PREFIX, SEARCH_PREFIX, usePaletteStore } from './palette-store';

const CommandPalette = lazy(() => import('./command-palette'));

/** A modal dialog other than the palette has the keyboard. */
function otherDialogOpen(): boolean {
  return (
    document.querySelector(
      '[data-slot="dialog-content"]:not([data-palette]), [data-slot="alert-dialog-content"], [data-slot="sheet-content"]',
    ) !== null
  );
}

/**
 * The palette's keys (`palette.commands`, `palette.goto`) and the palette itself, loaded on first
 * use. Listened for on the document in the capture phase, so they work from anywhere, inside both
 * editors and the outline's title fields too (which stop every key they get). Signed out, nothing.
 */
export function CommandPaletteHost() {
  const signedIn = useRouterState({ select: (state) => state.location.pathname !== '/login' });
  const open = usePaletteStore((state) => state.query !== null);
  const [loaded, setLoaded] = useState(false);
  if (open && !loaded) setLoaded(true);

  useEffect(() => {
    // Signed out (an expired session) closes it: it must not pop up again after signing in.
    if (!signedIn) {
      usePaletteStore.getState().closePalette();
      return undefined;
    }
    const onKeyDown = (event: KeyboardEvent) => {
      const commands = matchesShortcut(event, 'palette.commands');
      const search = !commands && matchesShortcut(event, 'palette.search');
      if (!commands && !search && !matchesShortcut(event, 'palette.goto')) return;
      // The browser's own action (print, help) never runs, even where the palette does not open.
      event.preventDefault();
      event.stopPropagation();
      const palette = usePaletteStore.getState();
      if (palette.query === null && otherDialogOpen()) return;
      palette.openPalette(commands ? COMMANDS_PREFIX : search ? SEARCH_PREFIX : '');
    };
    document.addEventListener('keydown', onKeyDown, true);
    return () => document.removeEventListener('keydown', onKeyDown, true);
  }, [signedIn]);

  return loaded && signedIn ? (
    <Suspense fallback={null}>
      <CommandPalette />
    </Suspense>
  ) : null;
}
