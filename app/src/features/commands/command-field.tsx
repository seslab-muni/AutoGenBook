import { useEffect, useRef } from 'react';
import { Search } from 'lucide-react';

import { cn } from '@/lib/utils';

import { shortcutAria, shortcutLabel } from './bindings';
import { rememberFocusBeforeClick, usePaletteStore } from './palette-store';
import { paperCenter, subscribePaperCenter } from './paper-center';

/**
 * The header's search field (issue #304): what the palette is for people who never press its keys.
 * A button dressed as a search box - a real input would have to hand its first key over to the
 * palette's own box, and could lose it - that opens the palette under itself (the palette reads
 * where it is: `data-command-field`). A printable key typed on it goes into the palette's box. It
 * takes the free middle of the header and, when there is too little room, becomes an icon button
 * with the same name (a container query on its wrapper). Where a paper is shown it shares the
 * paper's centre (issue #306), kept inside the free middle; elsewhere it sits in the middle.
 */
function preloadPalette() {
  void import('./command-palette');
}

export function CommandField({ className }: { className?: string }) {
  const openPalette = usePaletteStore((state) => state.openPalette);
  const key = shortcutLabel('palette.goto');
  const wrapRef = useRef<HTMLDivElement>(null);
  const fieldRef = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    const wrap = wrapRef.current;
    const field = fieldRef.current;
    if (!wrap || !field) return;
    // A transform, set straight on the element: it moves the field without a re-render or a
    // layout pass, in the same frame as the pane it follows.
    const place = () => {
      const center = paperCenter();
      let shift = 0;
      if (center !== null) {
        const box = wrap.getBoundingClientRect();
        const width = field.offsetWidth;
        const free = box.width - width;
        const left = Math.min(Math.max(center - box.left - width / 2, 0), Math.max(free, 0));
        shift = Math.round(left - free / 2);
      }
      field.style.transform = shift ? `translateX(${shift}px)` : '';
      // An open palette stays under the field.
      const palette = usePaletteStore.getState();
      if (palette.query !== null) palette.reanchor();
    };
    place();
    const observer = new ResizeObserver(place);
    observer.observe(wrap);
    observer.observe(field);
    const unsubscribe = subscribePaperCenter(place);
    return () => {
      observer.disconnect();
      unsubscribe();
    };
  }, []);
  return (
    <div
      ref={wrapRef}
      className={cn('@container flex min-w-8 flex-1 basis-0 justify-center', className)}
    >
      <button
        ref={fieldRef}
        type="button"
        data-command-field=""
        aria-haspopup="dialog"
        aria-keyshortcuts={shortcutAria('palette.goto')}
        // Before the click moves the focus here: the palette gives it back to where the user was.
        onPointerDown={rememberFocusBeforeClick}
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
          'w-8 justify-center hover:bg-accent @min-[8rem]:w-full @min-[8rem]:max-w-md',
          '@min-[8rem]:justify-start @min-[8rem]:border @min-[8rem]:border-input',
          '@min-[8rem]:bg-background @min-[8rem]:px-2.5 @min-[8rem]:hover:bg-accent',
        )}
      >
        <Search className="size-4 shrink-0" />
        {/* The name, in words: shown in the box, read out from the icon button too. */}
        <span className="sr-only truncate @min-[8rem]:not-sr-only">Search</span>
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
