import { Search } from 'lucide-react';

import { cn } from '@/lib/utils';

import { shortcutAria, shortcutLabel } from './bindings';
import { usePaletteStore } from './palette-store';

/**
 * The header's search field (issue #304): what the palette is for people who never press its keys.
 * A button dressed as a search box - a real input would have to hand its first key over to the
 * palette's own box, and could lose it - that opens the palette under itself (the palette reads
 * where it is: `data-command-field`). A printable key typed on it goes into the palette's box. It
 * takes the free middle of the header and, when there is too little room, becomes an icon button
 * with the same name (a container query on its wrapper).
 */
function preloadPalette() {
  void import('./command-palette');
}

export function CommandField({ className }: { className?: string }) {
  const openPalette = usePaletteStore((state) => state.openPalette);
  const key = shortcutLabel('palette.goto');
  return (
    <div className={cn('@container flex min-w-8 flex-1 basis-0 justify-center', className)}>
      <button
        type="button"
        data-command-field=""
        aria-haspopup="dialog"
        aria-keyshortcuts={shortcutAria('palette.goto')}
        onClick={() => openPalette('')}
        // The palette loads on first use: start fetching it when the field is about to be used.
        onPointerEnter={preloadPalette}
        onFocus={preloadPalette}
        onKeyDown={(event) => {
          // Typing on the field starts the search with that character.
          // (AltGr on Windows arrives as Ctrl+Alt and types a character too.)
          const altGr = event.ctrlKey && event.altKey;
          if (
            event.key.length !== 1 ||
            event.key === ' ' ||
            (!altGr && (event.ctrlKey || event.metaKey || event.altKey))
          ) {
            return;
          }
          event.preventDefault();
          // Keys typed before the palette has come up add to its box, never replace it.
          const palette = usePaletteStore.getState();
          if (palette.query === null) openPalette(event.key);
          else palette.setQuery(palette.query + event.key);
        }}
        className={cn(
          'flex h-8 items-center gap-2 rounded-md text-sm text-muted-foreground outline-none',
          'focus-visible:ring-[3px] focus-visible:ring-ring/50',
          // Room enough: a search box; else an icon button.
          'w-8 justify-center hover:bg-accent @min-[11rem]:w-full @min-[11rem]:max-w-md',
          '@min-[11rem]:justify-start @min-[11rem]:border @min-[11rem]:border-input',
          '@min-[11rem]:bg-background @min-[11rem]:px-2.5 @min-[11rem]:hover:bg-accent',
        )}
      >
        <Search className="size-4 shrink-0" />
        {/* The name, in words: shown in the box, read out from the icon button too. */}
        <span className="sr-only truncate @min-[11rem]:not-sr-only">Search</span>
        <kbd
          aria-hidden="true"
          className="ml-auto hidden rounded border bg-background px-1.5 font-sans text-[11px] @min-[16rem]:inline"
        >
          {key}
        </kbd>
      </button>
    </div>
  );
}
