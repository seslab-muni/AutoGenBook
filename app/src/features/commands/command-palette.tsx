import { useQuery } from '@tanstack/react-query';
import { useNavigate, useRouterState } from '@tanstack/react-router';
import { Check, ChevronRight, FileText, FolderOpen, Sparkles, TextSearch } from 'lucide-react';
import { useEffect, useMemo, useRef, useState, type KeyboardEvent, type ReactNode } from 'react';

import { outline } from '@/api/queries/outline';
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
import type { Range } from '@/lib/text-match';
import { cn } from '@/lib/utils';

import { isShortcutId, shortcutAria, shortcutLabel, shortcutLabels } from './bindings';
import {
  commandLabel,
  rankChoices,
  rankCommands,
  rankProjects,
  rankSections,
  shortcutGroups,
  type Ranked,
} from './palette-items';
import { COMMANDS_PREFIX, SEARCH_PREFIX, SHORTCUTS_PREFIX, usePaletteStore } from './palette-store';
import { searchBook } from './book-search';
import { useRevealStore } from './reveal-store';
import { recentCommands, recentSections, recordCommand, recordSection } from './recents';
import { useCommands, type Command as PaletteCommand } from './registry';

const MAX_SECTIONS = 50;
const MAX_PROJECTS = 20;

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
  const bookQuery = searchMode ? search : '';

  // A two-step command waiting for its choice; it and the selection start over on every open.
  const [step, setStep] = useState<PaletteCommand | null>(null);
  const [stepQuery, setStepQuery] = useState('');
  const [selected, setSelected] = useState('');
  const [seen, setSeen] = useState({ opened, text, step });
  if (seen.opened !== opened || seen.text !== text || seen.step !== step) {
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
    enabled: open && !commandsMode && !shortcutsMode && !searchMode,
  });

  const bookHits = useMemo(
    () => (flat && bookQuery ? searchBook(flat.items, bookQuery) : []),
    [flat, bookQuery],
  );

  const groups: { key: string; heading?: string; rows: (Row & { content: ReactNode })[] }[] = [];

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
        rows: bookHits.map((hit) => ({
          value: `hit:${hit.nodeId}:${hit.start}`,
          label: `${hit.sectionNumber} ${hit.title}: ${hit.snippet}`,
          onSelect: () => {
            recordSection(projectId, hit.nodeId);
            finish(() => {
              useRevealStore.getState().reveal({
                nodeId: hit.nodeId,
                start: hit.start,
                end: hit.end,
                query: bookQuery,
                at: Date.now(),
              });
              void navigate({
                to: '/p/$projectId',
                params: { projectId },
                search: { node: hit.nodeId },
              });
            });
          },
          content: (
            <>
              {hit.match === 'meaning' ? <Sparkles /> : <TextSearch />}
              <div className="min-w-0 flex-1">
                <div className="flex gap-2 text-xs text-muted-foreground">
                  <span className="font-mono tabular-nums">{hit.sectionNumber}</span>
                  <span className="truncate">{hit.title}</span>
                </div>
                <div className="line-clamp-2 text-sm">
                  <Highlighted text={hit.snippet} ranges={hit.snippetRanges} />
                </div>
              </div>
            </>
          ),
        })),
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
                  <span className="truncate text-xs text-muted-foreground">
                    {command.disabledReason}
                  </span>
                ) : null}
                <span className="ml-auto flex shrink-0 gap-1">
                  {row.keys.map((label, index) => (
                    <kbd
                      key={label}
                      className={cn(
                        'rounded border px-1.5 py-0.5 font-sans text-[11px]',
                        index === 0 ? 'font-medium text-foreground' : 'text-muted-foreground',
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
      rows: rankCommands(commands, search, recentCommands()).map(
        ({ item, ranges }: Ranked<PaletteCommand>) => {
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
                  item.disabledReason && 'opacity-60',
                )}
              >
                <span className="truncate">
                  <span className="text-muted-foreground">
                    <Highlighted text={label.slice(0, titleAt)} ranges={clip(ranges, 0, titleAt)} />
                  </span>
                  <Highlighted text={item.title} ranges={clip(ranges, titleAt, label.length)} />
                </span>
                {item.disabledReason ? (
                  <span className="ml-auto max-w-[50%] truncate text-xs text-muted-foreground">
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
        },
      ),
    });
  } else {
    if (projectId && flat) {
      groups.push({
        key: 'sections',
        rows: rankSections(flat.items, search, recentSections(projectId))
          .slice(0, MAX_SECTIONS)
          .map(({ item, ranges }) => ({
            value: `section:${item.id}`,
            onSelect: () => {
              recordSection(projectId, item.id);
              finish(
                () =>
                  void navigate({
                    to: '/p/$projectId',
                    params: { projectId },
                    search: { node: item.id },
                  }),
              );
            },
            content: (
              <>
                <FileText />
                <span className="w-10 shrink-0 font-mono text-xs text-muted-foreground tabular-nums">
                  {item.sectionNumber}
                </span>
                <span className="truncate">
                  <Highlighted text={item.title} ranges={ranges} />
                </span>
              </>
            ),
          })),
      });
    }
    if (projectList) {
      groups.push({
        key: 'projects',
        rows: rankProjects(projectList.items, search, projectId)
          .slice(0, MAX_PROJECTS)
          .map(({ item, ranges }) => ({
            value: `project:${item.id}`,
            onSelect: () =>
              finish(() => void navigate({ to: '/p/$projectId', params: { projectId: item.id } })),
            content: (
              <>
                <FolderOpen />
                <span className="truncate">
                  <Highlighted text={item.title} ranges={ranges} />
                </span>
              </>
            ),
          })),
      });
    }
  }

  const rows = groups.flatMap((group) => group.rows);
  const active = rows.some((row) => row.value === selected) ? selected : (rows[0]?.value ?? '');

  // A second step is named after its command, so it is announced.
  const title = step
    ? step.title
    : commandsMode
      ? 'Commands'
      : shortcutsMode
        ? 'Keyboard shortcuts'
        : searchMode
          ? 'Search in the book'
          : 'Go to';
  const placeholder = step?.choose
    ? step.choose.placeholder
    : commandsMode
      ? 'Run a command'
      : shortcutsMode
        ? 'Search the shortcuts'
        : searchMode
          ? 'Search in the book'
          : projectId
            ? 'Go to a section or project'
            : 'Go to a project';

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
        </Command>
      </DialogContent>
    </Dialog>
  );
}
