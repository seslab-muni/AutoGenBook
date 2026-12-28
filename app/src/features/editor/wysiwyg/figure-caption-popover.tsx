import { useEffect, useRef, useState } from 'react';
import { Check, X } from 'lucide-react';

import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { ACTS_ON_TEXT } from '@/features/editor/lib/acts-on-text';

export interface CaptionRequest {
  /** The caption written in the placement now. */
  current: string;
  /** Client coordinates to open below. */
  x: number;
  y: number;
  /** Settles the request: the new caption, or `null` for cancel. */
  resolve: (value: string | null) => void;
}

/**
 * The caption of a placed figure, edited next to it: Enter applies; Escape, a press elsewhere or a
 * scroll cancels. An empty caption leaves the figure's own caption to the assembly.
 */
export function FigureCaptionPopover({ request }: { request: CaptionRequest }) {
  const [value, setValue] = useState(request.current);
  const input = useRef<HTMLInputElement>(null);

  const form = useRef<HTMLFormElement>(null);

  useEffect(() => {
    input.current?.focus();
    input.current?.select();
  }, []);

  // A press anywhere else, or a scroll (which would leave the form behind its figure), cancels.
  useEffect(() => {
    const { resolve } = request;
    const onPointerDown = (event: PointerEvent) => {
      if (!(event.target instanceof Node) || !form.current?.contains(event.target)) resolve(null);
    };
    const onScroll = (event: Event) => {
      if (!(event.target instanceof Node) || !form.current?.contains(event.target)) resolve(null);
    };
    // Focus going elsewhere (a Tab past its last button) cancels too (issue #506).
    const onFocus = (event: FocusEvent) => {
      if (!(event.target instanceof Node) || !form.current?.contains(event.target)) resolve(null);
    };
    document.addEventListener('pointerdown', onPointerDown, true);
    document.addEventListener('scroll', onScroll, true);
    document.addEventListener('focusin', onFocus, true);
    return () => {
      document.removeEventListener('pointerdown', onPointerDown, true);
      document.removeEventListener('scroll', onScroll, true);
      document.removeEventListener('focusin', onFocus, true);
    };
  }, [request]);

  return (
    <form
      ref={form}
      role="dialog"
      {...ACTS_ON_TEXT}
      aria-label="Figure caption"
      className="fixed z-50 flex w-96 max-w-[calc(100vw-2rem)] items-center gap-1.5 rounded-md border bg-popover p-2 font-sans text-popover-foreground shadow-md"
      style={{
        left: Math.max(8, Math.min(request.x, window.innerWidth - 400)),
        top: request.y + 8,
      }}
      onSubmit={(event) => {
        event.preventDefault();
        request.resolve(value);
      }}
      onKeyDown={(event) => {
        if (event.key === 'Escape') {
          event.preventDefault();
          event.stopPropagation();
          request.resolve(null);
        }
      }}
    >
      <Input
        ref={input}
        value={value}
        aria-label="Caption"
        className="h-8 text-sm"
        onChange={(event) => setValue(event.target.value)}
      />
      <Button type="submit" size="icon-sm" aria-label="Apply" title="Apply">
        <Check />
      </Button>
      <Button
        type="button"
        size="icon-sm"
        variant="ghost"
        aria-label="Cancel"
        title="Cancel"
        onClick={() => request.resolve(null)}
      >
        <X />
      </Button>
    </form>
  );
}
