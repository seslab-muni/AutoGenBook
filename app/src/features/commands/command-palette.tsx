import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useNavigate, useRouterState } from '@tanstack/react-router';
import {
  Check,
  ChevronDown,
  ChevronRight,
  CircleDashed,
  FileText,
  FolderOpen,
  Keyboard,
  KeyRound,
  Sparkles,
  SquareChevronRight,
  TextSearch,
} from 'lucide-react';
import { useEffect, useMemo, useRef, useState, type KeyboardEvent, type ReactNode } from 'react';

import { auth } from '@/api/queries/auth';
import { outline } from '@/api/queries/outline';
import { projectKeys } from '@/api/queries/keys';
import { outlineTextVersion, search as searchQueries } from '@/api/queries/search';
import { projects as projectQueries } from '@/api/queries/projects';
import {
  Command,
  CommandEmpty,
  CommandGroup,
  CommandInput,
  CommandItem,
  CommandList,
  CommandShortcut,
} from '@/components/ui/command';
import { Dialog, DialogContent, DialogTitle } from '@/components/ui/dialog';
import type { OutlineNode, ProjectSummary } from '@/api/types';
import type { Range } from '@/lib/text-match';
import { useDebouncedValue } from '@/lib/use-debounced-value';
import { cn } from '@/lib/utils';
import { useUiStore } from '@/stores/ui-store';

import { isShortcutId, shortcutAria, shortcutLabel, shortcutLabels } from './bindings';
import {
  commandLabel,
  rankChoices,
  rankCommands,
  rankProjects,
  rankSections,
  shortcutGroups,
  type Ranked,
  type RankedProject,
} from './palette-items';
import { COMMANDS_PREFIX, SEARCH_PREFIX, SHORTCUTS_PREFIX, usePaletteStore } from './palette-store';
import { MIN_QUERY_LENGTH, mergeHits, passageHits, searchBook, type BookHit } from './book-search';
import type { ShortcutId } from './keys';
import { useRevealStore } from './reveal-store';
import { recentCommands, recentSections, recordCommand, recordSection } from './recents';
import { useCommands, type Command as PaletteCommand } from './registry';

const MAX_SECTIONS = 50;
/** How many of each kind the combined view shows before its "Show all" row. */
const CAP_TYPED = 5;
/** What a hit's icon says, in its accessible name. */
const HIT_SUFFIX: Partial<Record<BookHit['match'], string>> = {
  meaning: ' (found by meaning)',
  weak: ' (weak match)',
};
/** The server search is asked once typing has paused this long. */
const SERVER_SEARCH_DELAY_MS = 300;
const CAP_PROJECTS = 3;
const CAP_EMPTY = 8;

/** `text` with the matched ranges marked. */
function Highlighted({ text, ranges }: { text: string; ranges: readonly Range[] }) {
  if (ranges.length === 0) return <>{text}</>;
  const parts: ReactNode[] = [];
  let at = 0;
  ranges.forEach(([start, end], index) => {
    if (start > at) parts.push(text.slice(at, start));
    parts.push(
      <mark key={index} className="bg-transparent font-semibold text-foreground">
        {text.slice(start, end)}
      </mark>,
    );
    at = end;
  });
  if (at < text.length) parts.push(text.slice(at));
  return <>{parts}</>;
}

/** The parts of `ranges` within `[start, end)`, counted from `start`. */
function clip(ranges: readonly Range[], start: number, end: number): Range[] {
  return ranges
    .filter(([from, to]) => to > start && from < end)
    .map(([from, to]) => [Math.max(from, start) - start, Math.min(to, end) - start] as const);
}

/** One row: what `Enter` does is the row's `onSelect`, not cmdk's (a refused command does nothing). */
interface Row {
  value: string;
  /** The row's accessible name, where its text alone does not read well. */
  label?: string;
  onSelect: () => void;
}

/**
 * The command palette (issue #288), one box with VS Code's modes: a leading `>` lists the commands
 * the open screens registered (recently run first; a refused one says why in its row, and a command
 * with a choice asks for it in a second step), no prefix goes to a section of the open book (by
 * title, fuzzily and without accents, or by number) or to another project. Up/Down move (wrapping),
 * Home/End, Enter runs, Escape closes and gives the focus back to where it was; the command runs
 * after that, so what it focuses keeps the focus. Lazily loaded by `CommandPaletteHost`.
 */
export default function CommandPalette() {
  const query = usePaletteStore((state) => state.query);
  const opened = usePaletteStore((state) => state.opened);
  const anchor = usePaletteStore((state) => state.anchor);
  const reanchor = usePaletteStore((state) => state.reanchor);
  const setQuery = usePaletteStore((state) => state.setQuery);
  const closePalette = usePaletteStore((state) => state.closePalette);
  const navigate = useNavigate();
  const projectId = useRouterState({
    select: (state) => /^\/p\/([^/]+)/.exec(state.location.pathname)?.[1] ?? null,
  });
  const open = query !== null;
  // While it fades out, the palette keeps showing what it showed (not the go-to list of an empty box).
  const [shown, setShown] = useState(query ?? '');
  if (query !== null && query !== shown) setShown(query);
  const text = query ?? shown;
  const commandsMode = text.startsWith(COMMANDS_PREFIX);
  const shortcutsMode = text.startsWith(SHORTCUTS_PREFIX);
  const searchMode = text.startsWith(SEARCH_PREFIX);
  const search = commandsMode || shortcutsMode || searchMode ? text.slice(1) : text;
  // Searched as typed: a 140-section book takes under 3 ms a query (`book-search.test.ts`). (React's
  // deferred value was tried and left the closed dialog on screen after a hit was opened.)
  const combinedMode = !commandsMode && !shortcutsMode && !searchMode;
  const bookQuery =
    searchMode || (combinedMode && search.trim().length >= MIN_QUERY_LENGTH) ? search : '';

  // A two-step command waiting for its choice; it and the selection start over on every open.
  const [step, setStep] = useState<PaletteCommand | null>(null);
  const [stepQuery, setStepQuery] = useState('');
  const [selected, setSelected] = useState('');
  /** A kind of result shown in full in the combined view ("Show all"). */
  const [expanded, setExpanded] = useState<string | null>(null);
  const [seen, setSeen] = useState({ opened, text, step });
  if (seen.opened !== opened || seen.text !== text || seen.step !== step) {
    if (seen.text !== text || seen.opened !== opened) setExpanded(null);
    if (seen.opened !== opened) {
      setStep(null);
      setStepQuery('');
    }
    setSelected('');
    setSeen({ opened, text, step: seen.opened !== opened ? null : step });
  }

  // What runs once the palette has closed and the focus is back where it was. Done as soon as it
  // closes (Radix lets the focus go during the fade-out), so a quick reopen cannot hold it back.
  const pendingRef = useRef<(() => void) | null>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const finish = (action: () => void) => {
    pendingRef.current = action;
    closePalette();
  };
  // Every open puts the caret at the end of the box. Radix does that only when its dialog mounts, and
  // a palette opened again before its closing animation ended is the same dialog: the focus would stay
  // where it was, and typing would go there.
  // Under the field again when the window changes size while it is open.
  useEffect(() => {
    if (!open) return undefined;
    window.addEventListener('resize', reanchor);
    return () => window.removeEventListener('resize', reanchor);
  }, [open, reanchor]);

  useEffect(() => {
    if (!open) return;
    const input = inputRef.current;
    if (!input) return;
    input.focus();
    input.setSelectionRange(input.value.length, input.value.length);
  }, [open, opened]);

  useEffect(() => {
    if (open) return;
    const target = usePaletteStore.getState().returnFocus;
    if (target?.isConnected) target.focus({ preventScroll: true });
    const action = pendingRef.current;
    pendingRef.current = null;
    action?.();
  }, [open]);

  const commands = useCommands();
  const { data: flat } = useQuery({
    ...outline.flat(projectId ?? ''),
    enabled: open && projectId !== null && !commandsMode && !shortcutsMode,
  });
  const { data: projectList } = useQuery({
    ...projectQueries.list({ limit: 100 }),
    enabled: open && combinedMode,
  });

  const exactHits = useMemo(
    () => (flat && bookQuery ? searchBook(flat.items, bookQuery) : []),
    [flat, bookQuery],
  );
  // The server's passages (#292: found by meaning too) join the exact hits once they come, asked
  // for when typing pauses - in the combined view only while its few rows of hits can show them
  // (its "Show all" goes to the search mode). Its weak matches only in the search mode: in the
  // combined view a command's name typed there would pull in unrelated passages.
  const serverQuery = useDebouncedValue(bookQuery.trim(), SERVER_SEARCH_DELAY_MS);
  const typing = serverQuery !== bookQuery.trim();
  const textVersion = useMemo(() => (flat ? outlineTextVersion(flat.items) : ''), [flat]);
  const { data: found } = useQuery({
    ...searchQueries.book(projectId ?? '', serverQuery, textVersion),
    enabled:
      open &&
      projectId !== null &&
      flat !== undefined &&
      !typing &&
      serverQuery.length >= MIN_QUERY_LENGTH &&
      (searchMode || exactHits.length < CAP_TYPED),
  });
  // Typing again drops the request of the query before (a disabled query is not cancelled).
  const queryClient = useQueryClient();
  useEffect(() => {
    if (typing && projectId)
      void queryClient.cancelQueries({ queryKey: projectKeys.search(projectId) });
  }, [typing, projectId, queryClient]);
  // Issue #481: no meaning search without one's own key (policy `required`): said once, at the end
  // of the hits, as the way to the account settings.
  const { data: me } = useQuery(auth.me());
  const needsKey =
    found?.index.state === 'unavailable' && me?.llmKeyPolicy === 'required' && !me.llmKey;
  const bookHits = useMemo(
    () =>
      flat && found && !typing
        ? mergeHits(exactHits, passageHits(found.results, flat.items, bookQuery), {
            weak: searchMode,
          })
        : exactHits,
    [flat, found, typing, bookQuery, exactHits, searchMode],
  );

  type PaletteRow = Row & { content: ReactNode };
  // (Sections and hits are listed only with a book open.)
  const bookId = projectId ?? '';

  function hitRow(hit: BookHit): PaletteRow {
    return {
      value: `hit:${hit.nodeId}:${hit.start}`,
      // The icon's meaning, for those who do not see it.
      label: `${hit.sectionNumber} ${hit.title}: ${hit.snippet}${HIT_SUFFIX[hit.match] ?? ''}`,
      onSelect: () => {
        recordSection(bookId, hit.nodeId);
        finish(() => {
          useRevealStore.getState().reveal({
            nodeId: hit.nodeId,
            start: hit.start,
            end: hit.end,
            query: bookQuery,
            ...(hit.passage !== undefined ? { passage: hit.passage } : {}),
            at: Date.now(),
          });
          void navigate({
            to: '/p/$projectId',
            params: { projectId: bookId },
            search: { node: hit.nodeId },
          });
        });
      },
      content: (
        <>
          {hit.match === 'weak' ? (
            <CircleDashed />
          ) : hit.match === 'meaning' ? (
            <Sparkles />
          ) : (
            <TextSearch />
          )}
          <div
            className={cn(
              'min-w-0 flex-1',
              // Muted, but legible on the selected row's background too.
              hit.match === 'weak' &&
                'text-muted-foreground in-data-[selected=true]:text-accent-foreground',
            )}
          >
            <div className="flex gap-2 text-xs text-muted-foreground in-data-[selected=true]:text-accent-foreground">
              <span className="font-mono tabular-nums">{hit.sectionNumber}</span>
              <span className="truncate">{hit.title}</span>
            </div>
            <div className="line-clamp-2 text-sm">
              <Highlighted text={hit.snippet} ranges={hit.snippetRanges} />
            </div>
          </div>
        </>
      ),
    };
  }

  function commandRow({ item, ranges }: Ranked<PaletteCommand>): PaletteRow {
    const label = commandLabel(item);
    const titleAt = label.length - item.title.length;
    const shortcut = isShortcutId(item.id) ? shortcutLabel(item.id) : null;
    return {
      value: `command:${item.id}`,
      onSelect: () => {
        if (item.disabledReason) return;
        if (item.choose) {
          setStep(item);
          setStepQuery('');
          return;
        }
        recordCommand(item.id);
        const run = item.run;
        finish(() => run?.());
      },
      content: (
        <div
          className={cn(
            'flex min-w-0 flex-1 items-center gap-2',
            // Muted, not faded: its reason must stay readable (opacity took it to 2.3:1, #414).
            item.disabledReason &&
              'text-muted-foreground in-data-[selected=true]:text-accent-foreground',
          )}
        >
          <span className="truncate">
            <span className="text-muted-foreground in-data-[selected=true]:text-accent-foreground">
              <Highlighted text={label.slice(0, titleAt)} ranges={clip(ranges, 0, titleAt)} />
            </span>
            <Highlighted text={item.title} ranges={clip(ranges, titleAt, label.length)} />
          </span>
          {item.disabledReason ? (
            <span className="ml-auto max-w-[50%] truncate text-xs text-muted-foreground in-data-[selected=true]:text-accent-foreground">
              {item.disabledReason}
            </span>
          ) : item.choose ? (
            <ChevronRight className="ml-auto" />
          ) : shortcut ? (
            <CommandShortcut>{shortcut}</CommandShortcut>
          ) : null}
        </div>
      ),
    };
  }

  function sectionRow({ item, ranges }: Ranked<OutlineNode>): PaletteRow {
    return {
      value: `section:${item.id}`,
      onSelect: () => {
        recordSection(bookId, item.id);
        finish(
          () =>
            void navigate({
              to: '/p/$projectId',
              params: { projectId: bookId },
              search: { node: item.id },
            }),
        );
      },
      content: (
        <>
          <FileText />
          <span className="w-10 shrink-0 font-mono text-xs text-muted-foreground tabular-nums in-data-[selected=true]:text-accent-foreground">
            {item.sectionNumber}
          </span>
          <span className="truncate">
            <Highlighted text={item.title} ranges={ranges} />
          </span>
        </>
      ),
    };
  }

  function projectRow({ item, ranges, ownerRanges }: RankedProject<ProjectSummary>): PaletteRow {
    return {
      value: `project:${item.id}`,
      // Two lines read as one name: the owner tells two projects of a similar title apart.
      label: [item.title, item.ownerName].filter(Boolean).join(', '),
      onSelect: () =>
        finish(() => void navigate({ to: '/p/$projectId', params: { projectId: item.id } })),
      content: (
        <>
          <FolderOpen />
          <div className="min-w-0 flex-1">
            <div className="truncate">
              <Highlighted text={item.title} ranges={ranges} />
            </div>
            {item.ownerName ? (
              <div className="truncate text-xs text-muted-foreground in-data-[selected=true]:text-accent-foreground">
                <Highlighted text={item.ownerName} ranges={ownerRanges} />
              </div>
            ) : null}
          </div>
        </>
      ),
    };
  }

  /** A way into one kind of result (the empty box): it switches to that kind's prefix. */
  function wayRow(
    key: string,
    title: string,
    icon: ReactNode,
    shortcut: ShortcutId | null,
    prefix: string,
  ): PaletteRow {
    return {
      value: `way:${key}`,
      onSelect: () => setQuery(prefix),
      content: (
        <>
          {icon}
          <span className="truncate">{title}</span>
          {shortcut ? <CommandShortcut>{shortcutLabel(shortcut)}</CommandShortcut> : null}
        </>
      ),
    };
  }

  const groups: { key: string; heading?: string; rows: PaletteRow[] }[] = [];

  if (step?.choose) {
    const chooser = step.choose;
    groups.push({
      key: 'choices',
      rows: rankChoices(chooser.choices(), stepQuery).map(({ item, ranges }) => ({
        value: `choice:${item.id}`,
        onSelect: () => {
          recordCommand(step.id);
          finish(() => chooser.run(item.id));
        },
        content: (
          <>
            <Check className={cn('size-4', item.current ? 'opacity-100' : 'opacity-0')} />
            <span className="truncate">
              <Highlighted text={item.title} ranges={ranges} />
            </span>
          </>
        ),
      })),
    });
  } else if (searchMode) {
    if (projectId && flat) {
      groups.push({
        key: 'hits',
        rows: bookHits.map(hitRow),
      });
    }
  } else if (shortcutsMode) {
    // Every key of the table, grouped by where it works; Enter runs it where it is a command now.
    for (const group of shortcutGroups(
      search,
      (id) => shortcutLabels(id),
      (id) => shortcutAria(id),
    )) {
      groups.push({
        key: `keys:${group.place}`,
        heading: group.title,
        rows: group.rows.map((row) => {
          const command = commands.find((item) => item.id === row.id);
          return {
            value: `key:${group.place}:${row.id}`,
            label: `${row.title}: ${row.keys.join(', or ')}${
              command?.disabledReason ? `. ${command.disabledReason}` : ''
            }`,
            onSelect: () => {
              if (!command?.run || command.disabledReason) return;
              recordCommand(command.id);
              const run = command.run;
              finish(() => run());
            },
            content: (
              <div className="flex min-w-0 flex-1 items-center gap-2">
                <span className="truncate">
                  <Highlighted text={row.title} ranges={row.ranges} />
                </span>
                {command?.disabledReason ? (
                  <span className="truncate text-xs text-muted-foreground in-data-[selected=true]:text-accent-foreground">
                    {command.disabledReason}
                  </span>
                ) : null}
                <span className="ml-auto flex shrink-0 gap-1">
                  {row.keys.map((label, index) => (
                    <kbd
                      key={label}
                      className={cn(
                        'rounded border px-1.5 py-0.5 font-sans text-[11px]',
                        index === 0
                          ? 'font-medium text-foreground'
                          : 'text-muted-foreground in-data-[selected=true]:text-accent-foreground',
                      )}
                    >
                      {label}
                    </kbd>
                  ))}
                </span>
              </div>
            ),
          };
        }),
      });
    }
  } else if (commandsMode) {
    groups.push({
      key: 'commands',
      rows: rankCommands(commands, search, recentCommands()).map(commandRow),
    });
  } else {
    // Go-to and everything else in one box (issue #304): the sections and projects first (this is
    // what Ctrl+P opens), then the commands, then the hits in the book's text; each kind capped so
    // none buries the others, with a row that shows all of it. With an empty box: the ways in, then
    // the sections visited lately. The prefixes still go straight to one kind.
    const typed = search.trim().length > 0;
    const more = (key: string, kind: string, onSelect: () => void): PaletteRow => ({
      value: `more:${key}`,
      label: `Show all ${kind}`,
      onSelect,
      content: (
        <>
          <ChevronDown />
          <span className="text-muted-foreground in-data-[selected=true]:text-accent-foreground">
            Show all
          </span>
        </>
      ),
    });
    const capped = <T,>(
      key: string,
      heading: string,
      items: readonly T[],
      cap: number,
      row: (item: T) => PaletteRow,
      showAll?: () => void,
    ) => {
      if (items.length === 0) return;
      const open = expanded === key || items.length <= cap;
      const kind = heading.toLowerCase();
      groups.push({
        key,
        heading,
        rows: [
          ...items.slice(0, open ? items.length : cap).map(row),
          ...(open
            ? []
            : [
                more(
                  key,
                  kind,
                  showAll ??
                    (() => {
                      setExpanded(key);
                      const next = items[cap];
                      if (next !== undefined) setSelected(row(next).value);
                    }),
                ),
              ]),
        ],
      });
    };
    if (!typed) {
      groups.push({
        key: 'ways',
        rows: [
          ...(projectId
            ? [
                wayRow(
                  'search',
                  'Search in the book',
                  <TextSearch />,
                  'palette.search',
                  SEARCH_PREFIX,
                ),
              ]
            : []),
          wayRow(
            'commands',
            'Commands',
            <SquareChevronRight />,
            'palette.commands',
            COMMANDS_PREFIX,
          ),
          wayRow('keys', 'Keyboard shortcuts', <Keyboard />, null, SHORTCUTS_PREFIX),
        ],
      });
    }
    if (projectId && flat) {
      capped(
        'sections',
        'Sections',
        rankSections(flat.items, search, recentSections(projectId)).slice(0, MAX_SECTIONS),
        typed ? CAP_TYPED : CAP_EMPTY,
        sectionRow,
      );
    }
    if (projectList && (typed || !projectId)) {
      capped(
        'projects',
        'Projects',
        // All of them behind "Show all": the hub's own filter, which this replaced, listed every match.
        rankProjects(projectList.items, search, projectId),
        typed && projectId ? CAP_PROJECTS : CAP_EMPTY,
        projectRow,
      );
    }
    if (typed) {
      capped(
        'commands',
        'Commands',
        rankCommands(commands, search, recentCommands()),
        CAP_TYPED,
        commandRow,
        () => setQuery(COMMANDS_PREFIX + search),
      );
      if (projectId) {
        capped('hits', 'In the text', bookHits, CAP_TYPED, hitRow, () =>
          setQuery(SEARCH_PREFIX + search),
        );
      }
    }
  }

  const rows = groups.flatMap((group) => group.rows);
  // With an empty box Enter still goes to the section visited last (the ways in are listed above
  // it for those who do not know the keys).
  const active = rows.some((row) => row.value === selected)
    ? selected
    : (rows.find((row) => !row.value.startsWith('way:'))?.value ?? rows[0]?.value ?? '');

  // A second step is named after its command, so it is announced.
  const title = step
    ? step.title
    : commandsMode
      ? 'Commands'
      : shortcutsMode
        ? 'Keyboard shortcuts'
        : searchMode
          ? 'Search in the book'
          : 'Search';
  const placeholder = step?.choose
    ? step.choose.placeholder
    : commandsMode
      ? 'Run a command'
      : shortcutsMode
        ? 'Search the shortcuts'
        : searchMode
          ? 'Search in the book'
          : 'Search';

  function onInputKeyDown(event: KeyboardEvent<HTMLInputElement>) {
    // Backspace in the empty second step goes back to the commands.
    if (event.key === 'Backspace' && step && stepQuery === '') {
      event.preventDefault();
      setStep(null);
    }
  }

  return (
    <Dialog open={open} onOpenChange={(next) => (next ? undefined : closePalette())}>
      <DialogContent
        data-palette=""
        showCloseButton={false}
        aria-describedby={undefined}
        className="top-[12vh] translate-y-0 gap-0 overflow-hidden p-0 sm:max-w-xl"
        // Under the header's search field when there is one (one palette, one place, whatever opened
        // it), at least as wide as the field.
        style={
          anchor
            ? { top: anchor.top, left: anchor.left, width: anchor.width, translate: 'none' }
            : undefined
        }
        // The focus goes back where it was in the effect above (Radix would give it to a trigger,
        // and there is none).
        onCloseAutoFocus={(event) => event.preventDefault()}
        // Radix would select the box's text (the `>`), and the first key typed would replace it.
        onOpenAutoFocus={(event) => {
          event.preventDefault();
          const input = inputRef.current;
          input?.focus();
          input?.setSelectionRange(input.value.length, input.value.length);
        }}
      >
        <DialogTitle className="sr-only">{title}</DialogTitle>
        <Command
          shouldFilter={false}
          loop
          // cmdk's Ctrl+N/J/P/K would take Ctrl+P, which switches to go-to while the palette is open.
          vimBindings={false}
          value={active}
          onValueChange={setSelected}
          label={title}
        >
          <CommandInput
            ref={inputRef}
            value={step ? stepQuery : text}
            onValueChange={(value) => (step ? setStepQuery(value) : setQuery(value))}
            onKeyDown={onInputKeyDown}
            placeholder={placeholder}
          />
          <CommandList className="max-h-[min(60vh,420px)]">
            <CommandEmpty>No matches</CommandEmpty>
            {groups
              .filter((group) => group.rows.length > 0)
              .map((group, index) => (
                // A line between the groups, not a separator element: a listbox may hold options only.
                <CommandGroup
                  key={group.key}
                  heading={group.heading}
                  className={cn(index > 0 && 'border-t')}
                >
                  {group.rows.map((row) => (
                    <CommandItem
                      key={row.value}
                      value={row.value}
                      aria-label={row.label}
                      onSelect={row.onSelect}
                    >
                      {row.content}
                    </CommandItem>
                  ))}
                </CommandGroup>
              ))}
          </CommandList>
          {searchMode && needsKey && !typing ? (
            <button
              type="button"
              className="flex w-full items-center gap-2 border-t px-3 py-2 text-left text-xs text-muted-foreground hover:bg-accent hover:text-accent-foreground focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
              onClick={() => finish(() => useUiStore.getState().openModal('account'))}
            >
              <KeyRound className="size-3.5 shrink-0 text-warning-text" aria-hidden="true" />
              Search by meaning needs your LLM API key
            </button>
          ) : null}
        </Command>
      </DialogContent>
    </Dialog>
  );
}
