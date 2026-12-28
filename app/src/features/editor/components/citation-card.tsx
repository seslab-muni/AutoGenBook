import {
  useContext,
  useEffect,
  useId,
  useLayoutEffect,
  useMemo,
  useReducer,
  useRef,
  useState,
} from 'react';
import { BookMarked, FileX, X } from 'lucide-react';

import { Button } from '@/components/ui/button';
import { Popover, PopoverAnchor, PopoverContent } from '@/components/ui/popover';
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip';
import { ReferenceText } from '@/features/editor/components/reference-text';
import { STATUS_ICON, STATUS_TONE } from '@/features/editor/lib/citation-chip-classes';
import {
  CitationStatusContext,
  STATUS_LABEL,
  chipStatus,
  type CitationEvidence,
  type CitationStatus,
} from '@/features/editor/lib/citation-evidence';
import { parseKbKey, type SourceNames } from '@/features/editor/lib/citation-keys';
import {
  clusterReferences,
  describeCluster,
  type CitationRendering,
} from '@/features/editor/lib/citation-rendering';
import type { RagCitation } from '@/features/editor/lib/rag-citation';
import {
  CITATION_DESELECT_EVENT,
  CITATION_SELECT_EVENT,
} from '@/features/editor/wysiwyg/citation-events';
import { keyboardActedLast } from '@/lib/input-modality';
import { cn } from '@/lib/utils';
import { useTextSurfaceStore } from '@/stores/text-surface-store';

/** How long a pointer rests on (or the keyboard stays at) a chip before its card peeks. */
export const CITATION_PEEK_DELAY_MS = 200;
const MARGIN = 8;

/** A citation a click, a tap, Enter or Space asked to pin: its chip's signature and offset. */
export interface OpenCitation {
  signature: string;
  /** Where its marker starts in the section's text, when known: picks its status and its chip. */
  offset: number | null;
}

/** A key's status as an icon with its name beside it (the one place a status is spelled out). */
export function StatusLine({ status, className }: { status: CitationStatus; className?: string }) {
  const Icon = STATUS_ICON[status];
  return (
    <span
      data-status={status}
      className={cn(
        'inline-flex items-center gap-1 font-sans text-xs',
        STATUS_TONE[status],
        className,
      )}
    >
      <Icon className="size-3.5 shrink-0" aria-hidden="true" />
      {STATUS_LABEL[status]}
    </span>
  );
}

/** The cited source is no longer in the project: its excerpt is still what the run read. */
function RemovedSource({ focusable }: { focusable: boolean }) {
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <span className="inline-flex text-muted-foreground" tabIndex={focusable ? 0 : -1}>
          <FileX className="size-3.5" aria-hidden="true" />
          <span className="sr-only">Source removed from the project</span>
        </span>
      </TooltipTrigger>
      <TooltipContent>Source removed from the project</TooltipContent>
    </Tooltip>
  );
}

/** A KB key whose source the run recorded but the project no longer has. */
function removed(
  key: string | undefined,
  citationsById: ReadonlyMap<string, RagCitation>,
  sourceNames: SourceNames,
): boolean {
  if (!key) return false;
  const sourceId = parseKbKey(key)?.sourceId ?? citationsById.get(key)?.kbSourceId;
  return Boolean(sourceId) && sourceNames.size > 0 && !sourceNames.has(sourceId!);
}

function chipOf(target: EventTarget | null): HTMLElement | null {
  return target instanceof Element ? target.closest<HTMLElement>('[data-cite-signature]') : null;
}

/**
 * The chip a pinned citation belongs to: the one at its offset, else the one the keyboard or the
 * Write view's selection is on, else the one last clicked (Safari does not focus a pressed button),
 * else the first of its signature. Asked at every render, so a chip
 * a new rendering replaced (the Write view redraws its atoms) is followed to its replacement.
 */
function findChip(
  root: HTMLElement,
  open: OpenCitation,
  clicked: HTMLElement | null = null,
): HTMLElement | null {
  const chips = [
    ...root.querySelectorAll<HTMLElement>(`[data-cite-signature="${CSS.escape(open.signature)}"]`),
  ];
  if (open.offset !== null) {
    const at = chips.find((chip) => chip.getAttribute('data-cite-offset') === String(open.offset));
    if (at) return at;
  }
  return (
    chips.find(
      (chip) => chip === document.activeElement || chip.closest('.ProseMirror-selectednode'),
    ) ??
    chips.find((chip) => chip === clicked) ??
    chips[0] ??
    null
  );
}

interface CitationCardProps {
  /** The element whose citation chips (`[data-cite-signature]`) it serves: both views live in it. */
  root: HTMLElement | null;
  citationsById: ReadonlyMap<string, RagCitation>;
  sourceNames: SourceNames;
  rendering: CitationRendering;
  /** What the last run read for each key (issue #367): the excerpt shown instead of the snippet. */
  evidenceByKey: ReadonlyMap<string, CitationEvidence>;
  /** The citation pinned by a click, a tap, Enter or Space on its chip. */
  pinned: OpenCitation | null;
  /** The card closed: `pinned` is what it showed (a click on another chip may have pinned that). */
  onUnpin: (pinned: OpenCitation) => void;
  /** The sources drawer at the bibliography. */
  onShowSources: () => void;
}

/**
 * The one surface a citation chip opens (issue #485): its cited works in the project's style, and
 * per key the status of the citation check, the locator and the excerpt the run read.
 *
 * It **peeks** after a short rest on the chip of a pointer that hovers (a mouse, a trackpad, a pen
 * held above the screen) or when the keyboard brings a chip focus (the read-only view's chips are
 * buttons) or the Write view's selection onto a citation atom: a `role="tooltip"` the chip is
 * described by, which never takes focus, takes no pointer, and closes on any other press, Escape,
 * scroll, or when the pointer or focus leaves. A finger cannot hover: nothing peeks for it.
 * Which input is in use is read from each event (`pointerType`, `keyboardActedLast`).
 *
 * A click, a tap, Enter or Space on the chip (Space on the Write view's selected atom) **pins**
 * the same card where it is: a non-modal dialog (Radix Popover, no backdrop) that takes focus,
 * shows its actions (the sources drawer, close) and the whole excerpts (it scrolls when they are
 * long), follows the chip when the text scrolls and closes once the chip is out of view. Escape
 * and the close button close it and give focus back to the chip or the editor; a click outside
 * closes it and leaves focus where the click put it; a click on another chip pins that one.
 *
 * Nothing peeks while the selection toolbar shows or a card is pinned (`text-surface-store.ts`).
 */
export function CitationCard({
  root,
  citationsById,
  sourceNames,
  rendering,
  evidenceByKey,
  pinned,
  onUnpin,
  onShowSources,
}: CitationCardProps) {
  const id = useId();
  const statuses = useContext(CitationStatusContext);
  // The toolbar or a form at the text shows: no peek (`text-surface-store.ts`).
  const toolbar = useTextSurfaceStore((state) => state.toolbar || state.form);
  const setPinnedSurface = useTextSurfaceStore((state) => state.setPinned);
  const [peeked, setPeeked] = useState<HTMLElement | null>(null);
  // The chip last clicked (or activated by Enter/Space), heard before the chip's own handler pins.
  const [clicked, setClicked] = useState<HTMLElement | null>(null);
  useEffect(() => {
    if (!root) return undefined;
    const onClick = (event: Event) => {
      const chip = chipOf(event.target);
      if (chip && root.contains(chip)) setClicked(chip);
    };
    document.addEventListener('click', onClick, true);
    return () => document.removeEventListener('click', onClick, true);
  }, [root]);
  const contentRef = useRef<HTMLDivElement>(null);
  // The pinned citation the card shows, where focus goes back to when it closes by Escape or its
  // close button, and whether it closes by a click outside (focus stays where the click put it).
  const pin = useRef<{ pin: OpenCitation; target: HTMLElement | null; keep: boolean } | null>(null);
  // The chip focus is being handed back to: it does not peek for that (the card just closed).
  const quiet = useRef<HTMLElement | null>(null);

  // The toolbar came (a text range was selected): a peek that showed is gone, not only hidden.
  if (toolbar && peeked) setPeeked(null);
  const pinnedChip = pinned && root ? findChip(root, pinned, clicked) : null;
  const peekChip =
    peeked && !peeked.isConnected
      ? (root?.querySelector<HTMLElement>(
          `[data-cite-signature="${CSS.escape(peeked.getAttribute('data-cite-signature') ?? '')}"]`,
        ) ?? null)
      : peeked;
  const mode: 'peek' | 'pinned' | null = pinnedChip
    ? 'pinned'
    : peekChip && !toolbar
      ? 'peek'
      : null;
  const chip = pinnedChip ?? (mode === 'peek' ? peekChip : null);
  const isPinned = mode === 'pinned';
  const virtualRef = useMemo(() => ({ current: chip as HTMLElement }), [chip]);

  useEffect(() => {
    setPinnedSurface(isPinned);
    return () => setPinnedSurface(false);
  }, [isPinned, setPinnedSurface]);

  // The chip is looked up while rendering, before the text's own update reaches the page: when a
  // new rendering or status replaces the chip element, render again to follow it (or let it go).
  const [, refresh] = useReducer((n: number) => n + 1, 0);
  useLayoutEffect(() => {
    if (!chip || !root) return undefined;
    if (!chip.isConnected) refresh();
    const observer = new MutationObserver(() => {
      if (!chip.isConnected) refresh();
    });
    observer.observe(root, { childList: true, subtree: true });
    return () => observer.disconnect();
  }, [chip, root]);

  // Peeks: a hovering pointer's rest, the keyboard's focus or selection. None while pinned.
  useEffect(() => {
    if (!root || isPinned) return undefined;
    let timer: number | undefined;
    let pending: HTMLElement | null = null;
    let pendingByKeyboard = false;
    const show = (chip: HTMLElement, byKeyboard = false) => {
      if (chip === pending) return;
      window.clearTimeout(timer);
      pending = chip;
      pendingByKeyboard = byKeyboard;
      timer = window.setTimeout(() => {
        // Shown: no longer pending (a scroll then closes it, and the same chip can peek again).
        pending = null;
        pendingByKeyboard = false;
        setPeeked(chip);
      }, CITATION_PEEK_DELAY_MS);
    };
    const hide = (chip: HTMLElement) => {
      if (pending === chip) {
        window.clearTimeout(timer);
        pending = null;
      }
      setPeeked((current) => (current === chip ? null : current));
    };
    const hideAll = () => {
      window.clearTimeout(timer);
      pending = null;
      setPeeked(null);
    };
    // A press is not a hover. On the chip that peeks, the card stays: the click pins it in place.
    // Anywhere else, or on a chip about to peek, nothing stays or comes.
    const onPress = (event: Event) => {
      const pressed = chipOf(event.target);
      window.clearTimeout(timer);
      pending = null;
      setPeeked((current) => (current && pressed === current ? current : null));
    };
    const onHover = (event: Event) => {
      if ((event as PointerEvent).pointerType === 'touch') return;
      const chip = chipOf(event.target);
      if (chip) show(chip);
    };
    const onReach = (event: Event) => {
      const chip = chipOf(event.target);
      if (!chip || chip === quiet.current) return;
      // Only the keyboard's move: not a tap's or a click's focus or selection.
      if (keyboardActedLast()) show(chip, true);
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
    const onFocusOut = (event: Event) => {
      // Focus left the text for good (a dialog, the palette): no peek stays on top of it.
      const next = (event as FocusEvent).relatedTarget;
      if (!(next instanceof Node && root.contains(next))) hideAll();
      else onLeave(event);
    };
    // A scroll moves the chip from the pointer: what peeks closes, and one the pointer was about to
    // bring never comes. One the keyboard brought stays due (the editor scrolls the selection into
    // view as it moves onto the atom).
    const onScroll = () => {
      if (!pendingByKeyboard) {
        window.clearTimeout(timer);
        pending = null;
      }
      setPeeked(null);
    };
    const listeners: [string, (event: Event) => void][] = [
      ['pointerover', onHover],
      ['pointerout', onOut],
      ['focusin', onReach],
      ['focusout', onFocusOut],
      [CITATION_SELECT_EVENT, onReach],
      [CITATION_DESELECT_EVENT, onLeave],
    ];
    for (const [type, listener] of listeners) root.addEventListener(type, listener);
    // Anywhere on the page, before anything acts on it.
    document.addEventListener('pointerdown', onPress, true);
    window.addEventListener('scroll', onScroll, true);
    window.addEventListener('resize', hideAll);
    return () => {
      window.clearTimeout(timer);
      for (const [type, listener] of listeners) root.removeEventListener(type, listener);
      document.removeEventListener('pointerdown', onPress, true);
      window.removeEventListener('scroll', onScroll, true);
      window.removeEventListener('resize', hideAll);
      setPeeked(null);
    };
  }, [root, isPinned]);

  // The chip says what it opens: described by the peek, expanded while pinned (a button only;
  // the Write view's atom is an image whose name says Space opens it).
  useEffect(() => {
    if (!chip) return undefined;
    if (!isPinned) {
      chip.setAttribute('aria-describedby', id);
      return () => {
        if (chip.getAttribute('aria-describedby') === id) chip.removeAttribute('aria-describedby');
      };
    }
    if (chip.tagName !== 'BUTTON') return undefined;
    chip.setAttribute('aria-expanded', 'true');
    chip.setAttribute('aria-controls', id);
    return () => {
      chip.removeAttribute('aria-expanded');
      chip.removeAttribute('aria-controls');
    };
  }, [chip, isPinned, id]);

  // Pinned, it follows its chip while the text scrolls; once the chip has left the view the card
  // closes as Escape closes it (no card left open, holding focus, out of sight).
  useEffect(() => {
    if (!isPinned || !chip || typeof IntersectionObserver === 'undefined') return undefined;
    const observer = new IntersectionObserver(([entry]) => {
      // A chip replaced by a new rendering is followed, not let go (above).
      if (entry && !entry.isIntersecting && entry.target.isConnected && pinned) onUnpin(pinned);
    });
    observer.observe(chip);
    return () => observer.disconnect();
  }, [isPinned, chip, pinned, onUnpin]);

  // Its chip is gone from the text (an edit, another view): the citation is let go, so it cannot
  // pop up again later should a chip of that signature come back.
  useEffect(() => {
    if (pinned && root && !pinnedChip) onUnpin(pinned);
  }, [pinned, root, pinnedChip, onUnpin]);

  // Pinned (or moved to another chip): the card takes focus (once it is there; the first time,
  // `onOpenAutoFocus` does it) and remembers where to give it back - the chip when it is a button,
  // else the editor that had focus. A chip a new rendering replaced only updates that target:
  // focus stays where it is in the card.
  useEffect(() => {
    if (!pinned || !pinnedChip) return;
    const record = pin.current;
    const button = pinnedChip.tagName === 'BUTTON' ? pinnedChip : null;
    if (record?.pin === pinned) {
      if (button) record.target = button;
      return;
    }
    const active = document.activeElement;
    const inCard = active instanceof Node && Boolean(contentRef.current?.contains(active));
    pin.current = {
      pin: pinned,
      target:
        button ??
        (inCard
          ? (record?.target ?? null)
          : active instanceof HTMLElement && root?.contains(active)
            ? active
            : null),
      keep: false,
    };
    const content = contentRef.current;
    if (!content) return;
    // Focused again, so a screen reader announces the card for the chip it moved to.
    if (document.activeElement === content) content.blur();
    content.focus({ preventScroll: true });
  }, [pinned, pinnedChip, root]);

  const close = () => {
    if (pinned) onUnpin(pinned);
    else setPeeked(null);
  };

  if (!chip || !mode) return null;
  const signature = chip.getAttribute('data-cite-signature') ?? '';
  const references = clusterReferences(signature, citationsById, sourceNames, rendering);
  const offsetAttr = chip.getAttribute('data-cite-offset');
  const cluster = chipStatus(statuses, signature, offsetAttr === null ? null : Number(offsetAttr));
  const readOf = new Map(cluster?.keys.map((k) => [k.key, k]) ?? []);
  const label = describeCluster(signature, citationsById, sourceNames, rendering).label;

  return (
    <Popover
      open
      onOpenChange={(open) => {
        if (!open) close();
      }}
    >
      <PopoverAnchor virtualRef={virtualRef} />
      <PopoverContent
        ref={contentRef}
        id={id}
        role={isPinned ? 'dialog' : 'tooltip'}
        aria-label={isPinned ? label : undefined}
        tabIndex={-1}
        side="bottom"
        align="start"
        sideOffset={6}
        collisionPadding={MARGIN}
        data-citation-card={mode}
        // Pinned, the topmost surface: its Escape goes no further (the margin's side sheet, the
        // editor). A peek is a tooltip: what has focus still gets its Escape.
        onEscapeKeyDown={(event) => {
          if (isPinned) event.stopPropagation();
        }}
        onOpenAutoFocus={(event) => {
          event.preventDefault();
          if (isPinned) contentRef.current?.focus({ preventScroll: true });
        }}
        onCloseAutoFocus={(event) => {
          event.preventDefault();
          // Run after the card is gone: only for the citation it showed, not one pinned since.
          const record = pin.current;
          if (!record || record.pin !== pinned) return;
          pin.current = null;
          let target = record.target;
          if (target && !target.isConnected && target.tagName === 'BUTTON' && root) {
            target = findChip(root, record.pin, clicked);
          }
          if (record.keep || !target?.isConnected) return;
          // The keyboard closed it: focus goes back without the card peeking again.
          quiet.current = chipOf(target);
          target.focus({ preventScroll: true });
          quiet.current = null;
        }}
        onInteractOutside={(event) => {
          const target = event.target;
          // Pressing its own chip keeps it (the click pins it again); anything else closes it.
          if (target instanceof Node && chip.contains(target)) {
            event.preventDefault();
            return;
          }
          if (isPinned && pin.current) pin.current.keep = true;
        }}
        className={cn(
          'w-max max-w-[min(28rem,calc(100vw-1rem))] rounded-lg px-3.5 py-3 text-sm leading-snug shadow-lg',
          isPinned
            ? 'max-h-[min(32rem,var(--radix-popover-content-available-height))] overflow-y-auto'
            : 'pointer-events-none max-h-[min(32rem,var(--radix-popover-content-available-height))] overflow-hidden',
        )}
      >
        <div className="flex items-start gap-2">
          <div className="min-w-0 flex-1 space-y-3">
            {references.map((reference) => (
              <section
                key={reference.entry?.kbSourceId ?? reference.fallback}
                className="space-y-1.5"
              >
                <p className="flex items-start gap-1.5 font-serif">
                  {reference.entry?.label ? (
                    <span className="mt-0.5 font-sans text-xs font-semibold text-muted-foreground">
                      {reference.entry.label}
                    </span>
                  ) : null}
                  <span className="min-w-0 break-words">
                    {reference.entry ? (
                      <ReferenceText markdown={reference.entry.markdown} />
                    ) : (
                      <span className="font-sans text-xs">{reference.fallback}</span>
                    )}
                  </span>
                  {removed(reference.passages[0]?.key, citationsById, sourceNames) ? (
                    <RemovedSource focusable={isPinned} />
                  ) : null}
                </p>
                {reference.passages.map((passage) => {
                  const read = readOf.get(passage.key);
                  // The excerpt this citation read, else what the run read for its key, else the snippet.
                  const excerpt =
                    read?.excerpt || evidenceByKey.get(passage.key)?.excerpt || passage.snippet;
                  const status = read?.status;
                  if (!status && !passage.locator && !excerpt) return null;
                  return (
                    <div
                      key={passage.key}
                      data-citation-key={passage.key}
                      className="space-y-1 border-l-2 pl-2.5"
                    >
                      <p className="flex flex-wrap items-center gap-x-2.5 gap-y-0.5">
                        {status ? <StatusLine status={status} /> : null}
                        {passage.locator ? (
                          <span className="font-sans text-xs font-semibold">{passage.locator}</span>
                        ) : null}
                      </p>
                      {excerpt ? (
                        <blockquote
                          className={cn(
                            'font-serif text-[13px] leading-relaxed break-words text-foreground/90',
                            isPinned ? 'whitespace-pre-wrap' : 'line-clamp-3',
                          )}
                        >
                          {excerpt}
                        </blockquote>
                      ) : null}
                    </div>
                  );
                })}
              </section>
            ))}
          </div>
          {/* Laid out while it peeks too, so pinning it moves nothing; shown only pinned. */}
          <div
            aria-hidden={!isPinned || undefined}
            className={cn('-mt-1.5 -mr-2 flex shrink-0 gap-0.5', !isPinned && 'invisible')}
          >
            <Button
              type="button"
              variant="ghost"
              size="icon-xs"
              aria-label="Show in the sources"
              title="Show in the sources"
              tabIndex={isPinned ? 0 : -1}
              onClick={() => {
                close();
                onShowSources();
              }}
            >
              <BookMarked />
            </Button>
            <Button
              type="button"
              variant="ghost"
              size="icon-xs"
              aria-label="Close"
              title="Close"
              tabIndex={isPinned ? 0 : -1}
              onClick={close}
            >
              <X />
            </Button>
          </div>
        </div>
      </PopoverContent>
    </Popover>
  );
}
