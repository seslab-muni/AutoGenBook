import { useEffect, useRef, useState } from 'react';
import { ChevronDown, SlidersHorizontal } from 'lucide-react';

import { useUpdateOutlineNodeMutation } from '@/api/queries/outline';
import type { MathLevel, OutlineNode, OutlineNodeUpdate } from '@/api/types';
import { Button } from '@/components/ui/button';
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover';
import { Separator } from '@/components/ui/separator';
import { Slider } from '@/components/ui/slider';
import { Textarea } from '@/components/ui/textarea';
import { NodeSourcesSection } from '@/features/outline/components/node-sources-section';

const MATH_LEVELS: { value: MathLevel; label: string }[] = [
  { value: 'introductory', label: 'Introductory' },
  { value: 'rigorous', label: 'Rigorous' },
  { value: 'formal_proof', label: 'Formal proof' },
  { value: 'applied', label: 'Applied' },
];

const DEBOUNCE_MS = 500;

interface ChapterOptionsPopoverProps {
  projectId: string;
  node: OutlineNode;
  /** The project's flat outline — the Sources section resolves inherited scopes through it. */
  flat: readonly OutlineNode[];
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** Open with focus on the Sources section (scrolled into view) instead of the first field. */
  focusSources?: boolean;
}

/**
 * The editor header's "Chapter options" chip and its popover: the section's standing generation
 * settings (equation density, math level, sub-prompt) plus its source scope. Its page budget and
 * brief are edited in place on the outline row (issue #185).
 * Every field saves as it changes (sliders and text debounced, buttons immediate) — there is no
 * Save button. Replaces the outline row's Properties sheet (issue #182).
 */
export function ChapterOptionsPopover({
  projectId,
  node,
  flat,
  open,
  onOpenChange,
  focusSources = false,
}: ChapterOptionsPopoverProps) {
  const contentRef = useRef<HTMLDivElement>(null);
  return (
    <Popover open={open} onOpenChange={onOpenChange}>
      <PopoverTrigger asChild>
        <Button type="button" variant="outline" size="sm" className="shrink-0 rounded-full px-2.5">
          <SlidersHorizontal />
          <span className="sr-only @xl:not-sr-only">Chapter options</span>
          <ChevronDown className="hidden @md:block" />
        </Button>
      </PopoverTrigger>
      <PopoverContent
        align="start"
        aria-label="Chapter options"
        ref={contentRef}
        onOpenAutoFocus={(event) => {
          if (!focusSources) return;
          const content = contentRef.current;
          const target = content?.querySelector<HTMLElement>(
            '[data-sources-section] [role="radio"][aria-checked="true"], [data-sources-section] [role="radio"]',
          );
          if (!content || !target) return;
          event.preventDefault();
          target.focus({ preventScroll: true });
          // Radix sizes the content (`--radix-popover-content-available-height`) after this
          // handler runs, so scroll once layout has settled; centring keeps the section visible.
          requestAnimationFrame(() =>
            requestAnimationFrame(() => {
              const box = content.getBoundingClientRect();
              const at = target.getBoundingClientRect();
              content.scrollTop += at.top + at.height / 2 - (box.top + box.height / 2);
            }),
          );
        }}
        className="custom-scrollbar max-h-[min(36rem,var(--radix-popover-content-available-height))] w-96 max-w-[calc(100vw-2rem)] overflow-y-auto"
      >
        <ChapterOptionsForm projectId={projectId} node={node} flat={flat} />
      </PopoverContent>
    </Popover>
  );
}

function ChapterOptionsForm({
  projectId,
  node,
  flat,
}: {
  projectId: string;
  node: OutlineNode;
  flat: readonly OutlineNode[];
}) {
  const updateMutation = useUpdateOutlineNodeMutation(projectId, node.id);
  const [equationDensityLevel, setEquationDensityLevel] = useState(node.equationDensityLevel);
  const [subPrompt, setSubPrompt] = useState(node.subPrompt ?? '');
  const debounceRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  // Fields edited since the last debounced PATCH — merged, so closing the popover mid-debounce
  // still saves everything instead of dropping it.
  const pendingRef = useRef<OutlineNodeUpdate>({});
  const mutateRef = useRef(updateMutation.mutate);
  useEffect(() => {
    mutateRef.current = updateMutation.mutate;
  }, [updateMutation.mutate]);

  useEffect(() => {
    return () => {
      if (debounceRef.current) clearTimeout(debounceRef.current);
      if (Object.keys(pendingRef.current).length > 0) mutateRef.current(pendingRef.current);
    };
  }, []);

  function patchDebounced(body: OutlineNodeUpdate) {
    pendingRef.current = { ...pendingRef.current, ...body };
    if (debounceRef.current) clearTimeout(debounceRef.current);
    debounceRef.current = setTimeout(() => {
      const pending = pendingRef.current;
      pendingRef.current = {};
      updateMutation.mutate(pending);
    }, DEBOUNCE_MS);
  }

  return (
    <div className="flex flex-col gap-4">
      <div className="space-y-2">
        <div className="flex items-center justify-between text-xs font-medium text-foreground">
          <span>Equation density</span>
          <span className="text-muted-foreground">{equationDensityLevel}/5</span>
        </div>
        <Slider
          thumbLabels={['Equation density']}
          min={1}
          max={5}
          step={1}
          value={[equationDensityLevel]}
          onValueChange={([value]) => {
            if (value === undefined) return;
            setEquationDensityLevel(value);
            patchDebounced({ equationDensityLevel: value });
          }}
        />
      </div>

      <div className="space-y-2">
        <div className="text-xs font-medium text-foreground">Math level</div>
        <div className="grid grid-cols-2 gap-1.5">
          {MATH_LEVELS.map((option) => (
            <Button
              key={option.value}
              type="button"
              size="sm"
              variant={node.mathLevel === option.value ? 'default' : 'outline'}
              aria-pressed={node.mathLevel === option.value}
              onClick={() => updateMutation.mutate({ mathLevel: option.value })}
            >
              {option.label}
            </Button>
          ))}
        </div>
      </div>

      <div className="space-y-2">
        <label className="text-xs font-medium text-foreground" htmlFor="node-sub-prompt">
          Sub-prompt
        </label>
        <Textarea
          id="node-sub-prompt"
          rows={3}
          placeholder="Extra instructions for this section only"
          value={subPrompt}
          onChange={(event) => {
            setSubPrompt(event.target.value);
            patchDebounced({ subPrompt: event.target.value });
          }}
        />
      </div>

      <Separator />

      <NodeSourcesSection projectId={projectId} node={node} flat={flat} />
    </div>
  );
}
