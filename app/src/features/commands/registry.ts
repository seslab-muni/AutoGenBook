import { useEffect, useState, useSyncExternalStore } from 'react';

/** Where a command belongs: the palette shows it before the title ("Outline: Rename"). */
export type CommandGroup = 'App' | 'View' | 'Project' | 'Outline' | 'Section' | 'Editor';

/**
 * Something the user can do, by name: the palette lists it, a key in `BINDINGS` (under the same id)
 * runs it, menus and hints read its title and key. Features register their commands while they are
 * mounted (`useRegisterCommands`), since most of what a command does lives in their state.
 */
/** One option of a two-step command. */
export interface CommandChoice {
  id: string;
  title: string;
  /** The value in force now (marked in the list). */
  current?: boolean;
}

/** The second step of a command with a choice (Theme, Switch project ...). */
export interface CommandChooser {
  /** Shown in the empty box of the second step. */
  placeholder: string;
  choices: () => readonly CommandChoice[];
  run: (choiceId: string) => void;
}

interface CommandBase {
  /** Stable and unique among the registered commands; a command with a key uses its `ShortcutId`. */
  id: string;
  title: string;
  group: CommandGroup;
  /** More words the palette finds it by. */
  keywords?: readonly string[];
  /** Why it cannot run now; absent when it can. */
  disabledReason?: string | undefined;
}

/**
 * Something the user can do, by name: the palette lists it, a key in `BINDINGS` (under the same id)
 * runs it, menus and hints read its title and key. Features register their commands while they are
 * mounted (`useRegisterCommands`), since most of what a command does lives in their state. A command
 * either runs at once or first asks for one of its choices (`choose`).
 */
export type Command = CommandBase &
  ({ run: () => void; choose?: undefined } | { choose: CommandChooser; run?: undefined });

const owners = new Map<symbol, readonly Command[]>();
const listeners = new Set<() => void>();
let snapshot: readonly Command[] = [];

/** What a listener can see of a command: everything but `run` (which may change on every render). */
function shown(command: Command): string {
  return JSON.stringify([
    command.id,
    command.title,
    command.group,
    command.keywords ?? [],
    command.disabledReason ?? null,
    command.choose?.placeholder ?? null,
  ]);
}

function sameShown(a: readonly Command[] | undefined, b: readonly Command[]): boolean {
  return (
    a !== undefined && a.length === b.length && a.every((item, i) => shown(item) === shown(b[i]!))
  );
}

function latest(owner: symbol, id: string): Command | undefined {
  return owners.get(owner)?.find((item) => item.id === id);
}

/** A command as listeners get it: its handlers reach the latest ones its owner registered. */
function forwarding(owner: symbol, command: Command): Command {
  if (command.choose) {
    return {
      ...command,
      choose: {
        placeholder: command.choose.placeholder,
        choices: () => latest(owner, command.id)?.choose?.choices() ?? [],
        run: (choiceId) => latest(owner, command.id)?.choose?.run(choiceId),
      },
    };
  }
  return { ...command, run: () => latest(owner, command.id)?.run?.() };
}

function publish() {
  snapshot = [...owners.entries()].flatMap(([owner, commands]) =>
    commands.map((command) => forwarding(owner, command)),
  );
  for (const listener of listeners) listener();
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

function getSnapshot(): readonly Command[] {
  return snapshot;
}

/**
 * Puts `commands` in the registry under `owner`, replacing what it registered before. Listeners are
 * told only when something they can see changed: a component may hand in a new array (with new
 * handlers) on every render, and the registry always runs the latest handler.
 */
export function setCommands(owner: symbol, commands: readonly Command[]): void {
  if (commands.length === 0) {
    removeCommands(owner);
    return;
  }
  const previous = owners.get(owner);
  owners.set(owner, commands);
  if (!sameShown(previous, commands)) publish();
}

export function removeCommands(owner: symbol): void {
  if (owners.delete(owner)) publish();
}

/** Every command registered now, in registration order. */
export function getCommands(): readonly Command[] {
  return snapshot;
}

/** Runs the registered command `id` if it can run now; returns whether it ran. */
export function runCommand(id: string): boolean {
  const command = snapshot.find((item) => item.id === id);
  if (!command?.run || command.disabledReason) return false;
  command.run();
  return true;
}

/** The registered commands, kept current. */
export function useCommands(): readonly Command[] {
  return useSyncExternalStore(subscribe, getSnapshot, getSnapshot);
}

/**
 * Registers `commands` while the calling component is mounted. A new array on every render is fine:
 * listeners hear of a change only when a title, group, keyword or reason changes.
 */
export function useRegisterCommands(commands: readonly Command[]): void {
  const [owner] = useState(() => Symbol('commands'));
  useEffect(() => {
    setCommands(owner, commands);
  }, [owner, commands]);
  useEffect(() => () => removeCommands(owner), [owner]);
}
