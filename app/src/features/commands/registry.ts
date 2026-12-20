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

function publish() {
  snapshot = [...owners.values()].flat();
  for (const listener of listeners) listener();
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

function getSnapshot(): readonly Command[] {
  return snapshot;
}

/** Puts `commands` in the registry under `owner`, replacing what it registered before. */
export function setCommands(owner: symbol, commands: readonly Command[]): void {
  if (owners.get(owner) === commands) return;
  owners.set(owner, commands);
  publish();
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
 * Registers `commands` while the calling component is mounted. Pass a memoised array: a new array
 * replaces the previous one (and tells every listener).
 */
export function useRegisterCommands(commands: readonly Command[]): void {
  const [owner] = useState(() => Symbol('commands'));
  useEffect(() => {
    setCommands(owner, commands);
  }, [owner, commands]);
  useEffect(() => () => removeCommands(owner), [owner]);
}
