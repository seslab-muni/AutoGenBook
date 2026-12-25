import { useContext, useEffect, useId, useLayoutEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';

import { StatusLine } from '@/features/editor/components/citation-evidence-dialog';
import { ReferenceText } from '@/features/editor/components/reference-text';
import {
  CitationStatusContext,
  chipStatus,
  type CitationEvidence,
} from '@/features/editor/lib/citation-evidence';
import type { SourceNames } from '@/features/editor/lib/citation-keys';
import {
  clusterReferences,
  type CitationRendering,
} from '@/features/editor/lib/citation-rendering';
import type { RagCitation } from '@/features/editor/lib/rag-citation';
import {
  CITATION_DESELECT_EVENT,
  CITATION_SELECT_EVENT,
} from '@/features/editor/wysiwyg/citation-events';

/** How long a pointer rests on (or the keyboard stays at) a chip before its references show. */
export const CITATION_POPOVER_DELAY_MS = 200;
const GAP = 6;
const MARGIN = 8;

interface CitationPopoverProps {
  /** The element whose citation chips (`[data-cite-signature]`) it serves: both views live in it. */
  root: HTMLElement | null;
  citationsById: ReadonlyMap<string, RagCitation>;
  sourceNames: SourceNames;
  rendering: CitationRendering;
  /** What the last run read for each key (issue #367): the excerpt shown instead of the snippet. */
  evidenceByKey?: ReadonlyMap<string, CitationEvidence>;
}

const NO_EVIDENCE: ReadonlyMap<string, CitationEvidence> = new Map();

function chipOf(target: EventTarget | null): HTMLElement | null {
  return target instanceof Element ? target.closest<HTMLElement>('[data-cite-signature]') : null;
}

/**
 * The full references of a citation chip, in the project's style, with the passages it points at:
 * shown after a short rest of the pointer on the chip, when a chip takes keyboard focus (the
 * read-only view's chips are buttons) or when the Write view's selection lands on a citation atom.
 * A tooltip: it never takes focus, is described by the chip (`aria-describedby`), sits in a fixed
 * layer so nothing moves, and closes on Escape, on scroll and when the pointer or focus leaves.
 */
export function CitationPopover({
  root,
  citationsById,
  sourceNames,
  rendering,
  evidenceByKey = NO_EVIDENCE,
}: CitationPopoverProps) {
  const id = useId();
  const statuses = useContext(CitationStatusContext);
  const [anchor, setAnchor] = useState<HTMLElement | null>(null);
  const [position, setPosition] = useState<{ top: number; left: number } | null>(null);
  const popoverRef = useRef<HTMLDivElement>(null);
  // A new rendering replaces the Write view's chip elements: follow the chip to its replacement
  // (same cluster), or show nothing when it is gone.
  const live =
    anchor && !anchor.isConnected
      ? (root?.querySelector<HTMLElement>(
          `[data-cite-signature="${CSS.escape(anchor.getAttribute('data-cite-signature') ?? '')}"]`,
        ) ?? null)
      : anchor;

  useEffect(() => {
    if (!root) return undefined;
    let timer: number | undefined;
    let pending: HTMLElement | null = null;
    const show = (chip: HTMLElement) => {
      if (chip === pending) return;
      window.clearTimeout(timer);
      pending = chip;
      timer = window.setTimeout(() => setAnchor(chip), CITATION_POPOVER_DELAY_MS);
    };
    const hide = (chip: HTMLElement) => {
      if (pending === chip) {
        window.clearTimeout(timer);
        pending = null;
      }
      setAnchor((current) => (current === chip ? null : current));
    };
    const onOver = (event: Event) => {
      const chip = chipOf(event.target);
      if (chip) show(chip);
    };
    const onOut = (event: Event) => {
      const chip = chipOf(event.target);
      const next = (event as PointerEvent).relatedTarget;
      if (chip && !(next instanceof Node && chip.contains(next))) hide(chip);
    };
    const onLeave = (event: Event) => {
      const chip = chipOf(event.target);
      if (chip) hide(chip);
    };
    const listeners: [string, (event: Event) => void][] = [
      ['pointerover', onOver],
      ['pointerout', onOut],
      ['focusin', onOver],
      ['focusout', onLeave],
      [CITATION_SELECT_EVENT, onOver],
      [CITATION_DESELECT_EVENT, onLeave],
    ];
    for (const [type, listener] of listeners) root.addEventListener(type, listener);
    return () => {
      window.clearTimeout(timer);
      for (const [type, listener] of listeners) root.removeEventListener(type, listener);
      setAnchor(null);
    };
  }, [root]);

  useEffect(() => {
    if (!live) return undefined;
    const anchor = live;
    anchor.setAttribute('aria-describedby', id);
    const close = () => setAnchor(null);
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') close();
    };
    document.addEventListener('keydown', onKey, true);
    window.addEventListener('scroll', close, true);
    window.addEventListener('resize', close);
    return () => {
      if (anchor.getAttribute('aria-describedby') === id)
        anchor.removeAttribute('aria-describedby');
      document.removeEventListener('keydown', onKey, true);
      window.removeEventListener('scroll', close, true);
      window.removeEventListener('resize', close);
      setPosition(null);
    };
  }, [live, id]);

  // Below the chip, or above it when there is no room; kept inside the viewport.
  useLayoutEffect(() => {
    if (!live || !popoverRef.current) return;
    const rect = live.getBoundingClientRect();
    const { offsetWidth: width, offsetHeight: height } = popoverRef.current;
    const below = rect.bottom + GAP;
    const top =
      below + height > window.innerHeight - MARGIN && rect.top - GAP - height > MARGIN
        ? rect.top - GAP - height
        : below;
    const left = Math.max(MARGIN, Math.min(rect.left, window.innerWidth - width - MARGIN));
    setPosition({ top, left });
  }, [live]);

  if (!live) return null;
  const signature = live.getAttribute('data-cite-signature') ?? '';
  const references = clusterReferences(signature, citationsById, sourceNames, rendering);
  const offsetAttr = live.getAttribute('data-cite-offset');
  const cluster = chipStatus(statuses, signature, offsetAttr === null ? null : Number(offsetAttr));
  const readOf = new Map(cluster?.keys.map((k) => [k.key, k]) ?? []);

  return createPortal(
    <div
      ref={popoverRef}
      id={id}
      role="tooltip"
      style={{
        top: position?.top ?? 0,
        left: position?.left ?? 0,
        visibility: position ? 'visible' : 'hidden',
      }}
      className="pointer-events-none fixed z-50 w-max max-w-md space-y-2.5 rounded-lg border bg-popover px-3.5 py-3 font-serif text-sm leading-snug text-popover-foreground shadow-lg"
    >
      {references.map((reference) => (
        <div key={reference.entry?.kbSourceId ?? reference.fallback} className="space-y-1">
          <p>
            {reference.entry?.label ? (
              <span className="mr-1.5 font-sans text-xs font-semibold text-muted-foreground">
                {reference.entry.label}
              </span>
            ) : null}
            {reference.entry ? (
              <ReferenceText markdown={reference.entry.markdown} />
            ) : (
              <span className="font-sans text-xs">{reference.fallback}</span>
            )}
          </p>
          {reference.passages.map((passage) => {
            const read = readOf.get(passage.key);
            const excerpt =
              read?.excerpt || evidenceByKey.get(passage.key)?.excerpt || passage.snippet;
            const status = read?.status;
            if (!status && !passage.locator && !excerpt) return null;
            return (
              <div
                key={passage.key}
                className="space-y-0.5 font-sans text-xs text-muted-foreground"
              >
                <p className="flex flex-wrap items-center gap-x-2">
                  {status ? <StatusLine status={status} /> : null}
                  {passage.locator ? (
                    <span className="font-semibold">{passage.locator}</span>
                  ) : null}
                </p>
                {excerpt ? <p className="line-clamp-3 italic">“{excerpt}”</p> : null}
              </div>
            );
          })}
        </div>
      ))}
    </div>,
    document.body,
  );
}
