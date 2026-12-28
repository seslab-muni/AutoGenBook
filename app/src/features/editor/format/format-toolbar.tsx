import {
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
  type ReactNode,
} from 'react';
import {
  BookMarked,
  Bold,
  Code,
  Heading,
  Heading1,
  Heading2,
  Heading3,
  Heading4,
  Heading5,
  Heading6,
  Italic,
  Link,
  List,
  ListOrdered,
  MoreHorizontal,
  Redo2,
  Sigma,
  SquareSigma,
  Table,
  Quote,
  Undo2,
  type LucideIcon,
} from 'lucide-react';
import { Toolbar } from 'radix-ui';

import { Button } from '@/components/ui/button';
import {
  DropdownMenu,
  DropdownMenuCheckboxItem,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuRadioGroup,
  DropdownMenuRadioItem,
  DropdownMenuShortcut,
  DropdownMenuSub,
  DropdownMenuSubContent,
  DropdownMenuSubTrigger,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu';
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip';
import { shortcutAria } from '@/features/commands/bindings';
import { isShortcutId } from '@/features/commands/keys';
import { ACTS_ON_TEXT } from '@/features/editor/lib/acts-on-text';
import { cn } from '@/lib/utils';

import { formatShortcut, formatTitle, notHereReason } from './format-commands';
import {
  CONTROL,
  FORMAT_GROUPS,
  formatStateStore,
  visibleCount,
  type Entry,
} from './format-layout';
import {
  HEADING_IDS,
  headingId,
  type FormatId,
  type FormatState,
  type FormatTarget,
} from './format-ids';

/**
 * The formatting toolbar (issue #487): one row directly above the text, in the Write and the
 * Source view alike, running the open view's commands (`FormatTarget`) - the ones its keys and the
 * command palette run.
 *
 * - The order is fixed and is also the order in which controls give way to the "More" menu when the
 *   row is narrow (from the end): marks, structure, what a sourced course text inserts, history.
 * - A toggle is pressed (`aria-pressed`) while the selection is in its formatting.
 * - A control that cannot act is disabled, never hidden: `aria-disabled`, so it stays focusable and
 *   its tooltip names the reason on focus and hover; a click, a tap or Enter on it shows that tooltip
 *   too, which is how a finger (which never hovers) gets the reason.
 * - `role="toolbar"`: one tab stop, arrow keys, Home and End (Radix Toolbar).
 * - Tooltips open below the row, into the text, and close as the pointer leaves the control: never
 *   over the header's Write/Source switch on the way up to it.
 */

const ICONS: Partial<Record<FormatId, LucideIcon>> = {
  'editor.bold': Bold,
  'editor.italic': Italic,
  'editor.code': Code,
  'editor.link': Link,
  'editor.bulletList': List,
  'editor.orderedList': ListOrdered,
  'editor.quote': Quote,
  'editor.cite': BookMarked,
  'editor.math': Sigma,
  'editor.displayMath': SquareSigma,
  'editor.table': Table,
  'editor.undo': Undo2,
  'editor.redo': Redo2,
};

/** Toggles: pressed while the selection is in their formatting. */
const TOGGLES = new Set<FormatId>([
  'editor.bold',
  'editor.italic',
  'editor.code',
  'editor.link',
  'editor.bulletList',
  'editor.orderedList',
  'editor.quote',
  'editor.math',
  'editor.displayMath',
]);

/** The target's state, kept current. */
function useFormatState(target: FormatTarget | null): FormatState {
  const store = useMemo(() => formatStateStore(target), [target]);
  return useSyncExternalStore(store.subscribe, store.get, store.get);
}

/** Whether a finger may be the input (`any-pointer: coarse`): controls are 40 px there. */
function useCoarsePointer(): boolean {
  const query = '(any-pointer: coarse)';
  const [coarse, setCoarse] = useState(
    () => typeof window !== 'undefined' && !!window.matchMedia?.(query).matches,
  );
  useEffect(() => {
    const list = window.matchMedia?.(query);
    if (!list) return undefined;
    const update = () => setCoarse(list.matches);
    list.addEventListener('change', update);
    return () => list.removeEventListener('change', update);
  }, []);
  return coarse;
}

/** The content width of `ref`'s element (Infinity before it is measured, or without layout). */
function useWidth(ref: React.RefObject<HTMLElement | null>): number {
  const [width, setWidth] = useState(Number.POSITIVE_INFINITY);
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el || typeof ResizeObserver === 'undefined') return undefined;
    const observer = new ResizeObserver(([entry]) => {
      const next = entry?.contentRect.width ?? 0;
      setWidth(next > 0 ? next : Number.POSITIVE_INFINITY);
    });
    observer.observe(el);
    return () => observer.disconnect();
  }, [ref]);
  return width;
}

/** How long a reason stays up after a tap or click on a disabled control. */
const EXPLAIN_MS = 4000;

/** A tooltip that a press on its disabled trigger opens too (where nothing hovers: a finger). */
function useExplainingTooltip() {
  const [open, setOpen] = useState(false);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  useEffect(
    () => () => {
      if (timer.current) clearTimeout(timer.current);
    },
    [],
  );
  const explain = () => {
    setOpen(true);
    if (timer.current) clearTimeout(timer.current);
    timer.current = setTimeout(() => setOpen(false), EXPLAIN_MS);
  };
  return { open, setOpen, explain };
}

function TipText({
  title,
  shortcut,
  reason,
}: {
  title: string;
  shortcut?: string | null;
  reason?: string | null;
}) {
  return (
    <span className="flex flex-col gap-0.5">
      <span>
        {title}
        {shortcut ? <span className="ml-2 opacity-70">{shortcut}</span> : null}
      </span>
      {reason ? <span className="opacity-80">{reason}</span> : null}
    </span>
  );
}

const CONTROL_CLASS =
  'any-pointer-coarse:size-10 aria-pressed:bg-accent aria-pressed:text-accent-foreground aria-disabled:cursor-not-allowed aria-disabled:opacity-50';

function ToolButton({
  id,
  state,
  reason,
  onRun,
}: {
  id: FormatId;
  state: FormatState;
  /** Why it cannot act; null when it can. */
  reason: string | null;
  onRun: (id: FormatId) => void;
}) {
  const tip = useExplainingTooltip();
  const Icon = ICONS[id]!;
  const title = formatTitle(id);
  const shortcut = formatShortcut(id);
  return (
    <Tooltip open={tip.open} onOpenChange={tip.setOpen} disableHoverableContent>
      <TooltipTrigger asChild>
        <Toolbar.Button asChild>
          <Button
            type="button"
            variant="ghost"
            size="icon-sm"
            aria-label={title}
            aria-pressed={TOGGLES.has(id) ? state.active.has(id) : undefined}
            aria-disabled={reason ? true : undefined}
            aria-keyshortcuts={isShortcutId(id) ? shortcutAria(id) || undefined : undefined}
            data-format={id}
            className={CONTROL_CLASS}
            // The text keeps the focus and its selection while a pointer presses the button.
            onMouseDown={(event) => event.preventDefault()}
            onClick={(event) => {
              // (Not Radix's close-on-click: a press on a disabled control is what opens its reason.)
              event.preventDefault();
              if (reason) tip.explain();
              else onRun(id);
            }}
          >
            <Icon />
          </Button>
        </Toolbar.Button>
      </TooltipTrigger>
      <TooltipContent side="bottom">
        <TipText title={title} shortcut={shortcut} reason={reason} />
      </TooltipContent>
    </Tooltip>
  );
}

/** The heading menu's icon: the level the selection is at, or a plain heading mark. */
function HeadingGlyph({ heading }: { heading: number | null }) {
  switch (heading) {
    case 1:
      return <Heading1 />;
    case 2:
      return <Heading2 />;
    case 3:
      return <Heading3 />;
    case 4:
      return <Heading4 />;
    case 5:
      return <Heading5 />;
    case 6:
      return <Heading6 />;
    default:
      return <Heading />;
  }
}

/** The heading choices the section can have: the paragraph and its headings 1..`count`. */
function headingChoices(count: number): (FormatId & string)[] {
  return ['editor.paragraph', ...HEADING_IDS.slice(0, count)];
}

function HeadingRadios({
  state,
  count,
  onRun,
}: {
  state: FormatState;
  count: number;
  onRun: (id: FormatId) => void;
}) {
  const current = state.heading === null ? null : headingId(state.heading);
  return (
    <DropdownMenuRadioGroup
      value={current ?? ''}
      onValueChange={(value) => {
        // (The level it has already: nothing to do, not "back to a paragraph" as its key does.)
        if (value !== current) onRun(value as FormatId);
      }}
    >
      {headingChoices(count).map((id) => {
        const shortcut = formatShortcut(id);
        return (
          <DropdownMenuRadioItem
            key={id}
            value={id}
            data-format={id}
            disabled={id !== current && !state.can.has(id)}
          >
            {formatTitle(id)}
            {shortcut ? <DropdownMenuShortcut>{shortcut}</DropdownMenuShortcut> : null}
          </DropdownMenuRadioItem>
        );
      })}
    </DropdownMenuRadioGroup>
  );
}

function HeadingMenu({
  state,
  count,
  reason,
  onChoose,
  onClosed,
}: {
  state: FormatState;
  count: number;
  reason: string | null;
  onChoose: (id: FormatId) => void;
  onClosed: (event: Event) => void;
}) {
  const tip = useExplainingTooltip();
  const control = (
    <Button
      type="button"
      variant="ghost"
      size="icon-sm"
      aria-label="Heading"
      aria-disabled={reason ? true : undefined}
      data-format="heading"
      className={CONTROL_CLASS}
      onMouseDown={(event) => event.preventDefault()}
      onClick={(event) => {
        if (!reason) return;
        event.preventDefault();
        tip.explain();
      }}
      onKeyDown={(event) => {
        // (A disabled menu does not open: its reason shows instead.)
        if (reason && ['Enter', ' ', 'ArrowDown'].includes(event.key)) {
          event.preventDefault();
          tip.explain();
        }
      }}
      onPointerDown={(event) => {
        if (reason) event.preventDefault();
      }}
    >
      <HeadingGlyph heading={state.heading} />
    </Button>
  );
  return (
    <DropdownMenu modal={false}>
      <Tooltip open={tip.open} onOpenChange={tip.setOpen} disableHoverableContent>
        <TooltipTrigger asChild>
          <Toolbar.Button asChild>
            <DropdownMenuTrigger asChild>{control}</DropdownMenuTrigger>
          </Toolbar.Button>
        </TooltipTrigger>
        <TooltipContent side="bottom">
          <TipText title="Heading" reason={reason} />
        </TooltipContent>
      </Tooltip>
      <DropdownMenuContent align="start" onCloseAutoFocus={onClosed} {...ACTS_ON_TEXT}>
        <HeadingRadios state={state} count={count} onRun={onChoose} />
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

export interface FormatToolbarProps {
  target: FormatTarget | null;
  /** Why the section cannot be formatted now (read-only, LaTeX, loading); null when it can. */
  disabledReason: string | null;
  /** Reasons for single commands that cannot act (no source to cite). */
  reasons?: Partial<Record<FormatId, string>>;
  /** How many heading levels the section's text can have (`headingCount`). */
  headingCount: number;
  className?: string;
}

export function FormatToolbar({
  target,
  disabledReason,
  reasons = {},
  headingCount,
  className,
}: FormatToolbarProps) {
  const state = useFormatState(disabledReason ? null : target);
  const coarse = useCoarsePointer();
  const rowRef = useRef<HTMLDivElement>(null);
  const width = useWidth(rowRef);
  const shown = visibleCount(width, coarse ? CONTROL.coarse : CONTROL.fine);
  /**
   * A command chosen from a menu: run once the menu has closed and would put the focus back on its
   * button (`onCloseAutoFocus`), so the command's own focus - the text, a prompt - stays.
   */
  const pending = useRef<FormatId | null>(null);

  const reasonFor = (id: FormatId): string | null =>
    disabledReason ?? (state.can.has(id) ? null : (reasons[id] ?? notHereReason(id)));
  const headingIds = headingChoices(headingCount);
  const headingReason =
    disabledReason ??
    (headingCount === 0
      ? 'This section can have no headings of its own.'
      : state.heading === null ||
          !headingIds.some((id) => state.can.has(id) || state.active.has(id))
        ? 'Headings go in paragraphs, not in lists, quotes or code.'
        : null);

  const run = (id: FormatId) => {
    target?.run(id);
  };
  const flushPending = (event: Event) => {
    const id = pending.current;
    pending.current = null;
    // Closed without a choice (Escape): the focus goes back to the menu's button, as Radix does.
    if (!id) return;
    event.preventDefault();
    run(id);
  };

  const flat = FORMAT_GROUPS.flat();
  const visible = new Set(flat.slice(0, shown));
  const overflow = flat.slice(shown);

  const children: ReactNode[] = [];
  FORMAT_GROUPS.forEach((group, index) => {
    const items = group.filter((entry) => visible.has(entry));
    if (items.length === 0) return;
    if (index > 0 && children.length > 0) {
      children.push(
        <Toolbar.Separator key={`sep-${index}`} className="mx-1 h-5 w-px shrink-0 bg-border" />,
      );
    }
    for (const entry of items) {
      children.push(
        entry === 'heading' ? (
          <HeadingMenu
            key="heading"
            state={state}
            count={headingCount}
            reason={headingReason}
            onChoose={(id) => (pending.current = id)}
            onClosed={flushPending}
          />
        ) : (
          <ToolButton key={entry} id={entry} state={state} reason={reasonFor(entry)} onRun={run} />
        ),
      );
    }
  });

  return (
    <Toolbar.Root
      ref={rowRef}
      aria-label="Formatting"
      data-format-view={target?.view}
      {...ACTS_ON_TEXT}
      className={cn(
        'flex h-10 shrink-0 items-center gap-0.5 overflow-hidden border-b px-2 any-pointer-coarse:h-12',
        className,
      )}
    >
      {children}
      {overflow.length > 0 ? (
        <MoreMenu
          entries={overflow}
          state={state}
          headingCount={headingCount}
          headingReason={headingReason}
          disabledReason={disabledReason}
          reasonFor={reasonFor}
          onChoose={(id) => (pending.current = id)}
          onClosed={flushPending}
        />
      ) : null}
    </Toolbar.Root>
  );
}

function MoreMenu({
  entries,
  state,
  headingCount,
  headingReason,
  disabledReason,
  reasonFor,
  onChoose,
  onClosed,
}: {
  entries: readonly Entry[];
  state: FormatState;
  headingCount: number;
  headingReason: string | null;
  disabledReason: string | null;
  reasonFor: (id: FormatId) => string | null;
  onChoose: (id: FormatId) => void;
  onClosed: (event: Event) => void;
}) {
  const tip = useExplainingTooltip();
  return (
    <DropdownMenu modal={false}>
      <Tooltip open={tip.open} onOpenChange={tip.setOpen} disableHoverableContent>
        <TooltipTrigger asChild>
          <Toolbar.Button asChild>
            <DropdownMenuTrigger asChild>
              <Button
                type="button"
                variant="ghost"
                size="icon-sm"
                aria-label="More formatting"
                aria-disabled={disabledReason ? true : undefined}
                className={cn(CONTROL_CLASS, 'ml-auto')}
                onMouseDown={(event) => event.preventDefault()}
                onPointerDown={(event) => {
                  if (disabledReason) event.preventDefault();
                }}
                onClick={(event) => {
                  if (!disabledReason) return;
                  event.preventDefault();
                  tip.explain();
                }}
                onKeyDown={(event) => {
                  if (disabledReason && ['Enter', ' ', 'ArrowDown'].includes(event.key)) {
                    event.preventDefault();
                    tip.explain();
                  }
                }}
              >
                <MoreHorizontal />
              </Button>
            </DropdownMenuTrigger>
          </Toolbar.Button>
        </TooltipTrigger>
        <TooltipContent side="bottom">
          <TipText title="More formatting" reason={disabledReason} />
        </TooltipContent>
      </Tooltip>
      <DropdownMenuContent
        align="end"
        onCloseAutoFocus={onClosed}
        className="min-w-56"
        {...ACTS_ON_TEXT}
      >
        {entries.map((entry) => {
          if (entry === 'heading') {
            return (
              <DropdownMenuSub key="heading">
                <DropdownMenuSubTrigger disabled={headingReason !== null}>
                  <HeadingGlyph heading={state.heading} />
                  <MenuText title="Heading" reason={headingReason} />
                </DropdownMenuSubTrigger>
                <DropdownMenuSubContent {...ACTS_ON_TEXT}>
                  <HeadingRadios state={state} count={headingCount} onRun={onChoose} />
                </DropdownMenuSubContent>
              </DropdownMenuSub>
            );
          }
          const Icon = ICONS[entry]!;
          const reason = reasonFor(entry);
          const shortcut = formatShortcut(entry);
          return (
            <MenuEntry
              key={entry}
              toggle={TOGGLES.has(entry)}
              checked={state.active.has(entry)}
              data-format={entry}
              aria-disabled={reason ? true : undefined}
              className={reason ? 'opacity-60' : undefined}
              onSelect={(event: Event) => {
                // A disabled entry stays open on its reason (shown under its name).
                if (reason) event.preventDefault();
                else onChoose(entry);
              }}
            >
              <Icon />
              <MenuText title={formatTitle(entry)} reason={reason} />
              {shortcut && !reason ? <DropdownMenuShortcut>{shortcut}</DropdownMenuShortcut> : null}
            </MenuEntry>
          );
        })}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

/**
 * An entry of the "More" menu: a toggle stays a toggle there (`menuitemcheckbox`, checked while the
 * selection is in its formatting), an insert action is a plain item.
 */
function MenuEntry({
  toggle,
  checked,
  children,
  ...props
}: {
  toggle: boolean;
  checked: boolean;
  children: ReactNode;
  onSelect: (event: Event) => void;
  className: string | undefined;
  'aria-disabled': true | undefined;
  'data-format': string;
}) {
  return toggle ? (
    <DropdownMenuCheckboxItem checked={checked} {...props}>
      {children}
    </DropdownMenuCheckboxItem>
  ) : (
    // (Indented as far as a checkbox entry's text, so the icons line up.)
    <DropdownMenuItem {...props} className={cn('pl-8', props.className)}>
      {children}
    </DropdownMenuItem>
  );
}

function MenuText({ title, reason }: { title: string; reason: string | null }) {
  return (
    <span className="flex min-w-0 flex-col">
      <span>{title}</span>
      {reason ? <span className="text-xs text-muted-foreground">{reason}</span> : null}
    </span>
  );
}
