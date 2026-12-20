import { act, renderHook } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import {
  getCommands,
  removeCommands,
  runCommand,
  setCommands,
  useCommands,
  useRegisterCommands,
  type Command,
} from './registry';

function command(id: string, extra: Partial<Command> = {}): Command {
  return { id, title: id, group: 'App', run: vi.fn(), ...extra };
}

const owner = Symbol('test');

afterEach(() => removeCommands(owner));

describe('the command registry', () => {
  it('holds what is registered, in order, until it is removed', () => {
    const other = Symbol('other');
    setCommands(owner, [command('a'), command('b')]);
    setCommands(other, [command('c')]);
    expect(getCommands().map((item) => item.id)).toEqual(['a', 'b', 'c']);
    setCommands(owner, [command('d')]);
    expect(getCommands().map((item) => item.id)).toEqual(['d', 'c']);
    removeCommands(other);
    expect(getCommands().map((item) => item.id)).toEqual(['d']);
  });

  it('runs a command that can run, and refuses one with a reason', () => {
    const ready = command('ready');
    const refused = command('refused', { disabledReason: 'Not now.' });
    setCommands(owner, [ready, refused]);
    expect(runCommand('ready')).toBe(true);
    expect(ready.run).toHaveBeenCalledOnce();
    expect(runCommand('refused')).toBe(false);
    expect(refused.run).not.toHaveBeenCalled();
    expect(runCommand('missing')).toBe(false);
  });

  it("keeps a component's commands while it is mounted and tells the listeners", () => {
    const list = renderHook(() => useCommands());
    const first = [command('one')];
    const { rerender, unmount } = renderHook(({ commands }) => useRegisterCommands(commands), {
      initialProps: { commands: first },
    });
    expect(list.result.current.map((item) => item.id)).toEqual(['one']);
    const second = [command('two'), command('three')];
    rerender({ commands: second });
    expect(list.result.current.map((item) => item.id)).toEqual(['two', 'three']);
    act(() => unmount());
    expect(list.result.current).toEqual([]);
  });
});
