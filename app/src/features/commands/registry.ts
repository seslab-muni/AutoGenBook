import { useEffect, useState, useSyncExternalStore } from 'react';

/** Where a command belongs: the palette shows it before the title ("Outline: Rename"). */
export type CommandGroup = 'App' | 'View' | 'Project' | 'Outline' | 'Section' | 'Editor';

/**
 * Something the user can do, by name: the palette lists it, a key in `BINDINGS` (under the same id)
 * runs it, menus and hints read its title and key. Features register their commands while they are
 * mounted (`useRegisterCommands`), since most of what a command does lives in their state.
 */
export interface Command {
  /** Stable and unique among the registered commands; a command with a key uses its `ShortcutId`. */
  id: string;
  title: string;
  group: CommandGroup;
  /** More words the palette finds it by. */
  keywords?: readonly string[];
  /** Why it cannot run now; absent when it can. */
  disabledReason?: string | undefined;
  run: () => void;
}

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
  ]);
}

function sameShown(a: readonly Command[] | undefined, b: readonly Command[]): boolean {
  return (
    a !== undefined && a.length === b.length && a.every((item, i) => shown(item) === shown(b[i]!))
  );
}

/** The latest `run` of the command `id` registered by `owner`. */
function latestRun(owner: symbol, id: string): void {
  owners
    .get(owner)
    ?.find((item) => item.id === id)
    ?.run();
}

function publish() {
  snapshot = [...owners.entries()].flatMap(([owner, commands]) =>
    commands.map((command) => ({ ...command, run: () => latestRun(owner, command.id) })),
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
  if (!command || command.disabledReason) return false;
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
