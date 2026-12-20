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

function command(id: string, extra: { run?: () => void; disabledReason?: string } = {}): Command {
  return {
    id,
    title: id,
    group: 'App',
    run: extra.run ?? vi.fn(),
    ...(extra.disabledReason ? { disabledReason: extra.disabledReason } : {}),
  };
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

  it('tells the listeners only of what they can see, and always runs the latest handler', () => {
    const first = vi.fn();
    const second = vi.fn();
    setCommands(owner, [command('a', { run: first })]);
    const list = renderHook(() => useCommands());
    const before = list.result.current;
    setCommands(owner, [command('a', { run: second })]);
    expect(list.result.current).toBe(before);
    expect(runCommand('a')).toBe(true);
    expect(second).toHaveBeenCalledOnce();
    expect(first).not.toHaveBeenCalled();
    act(() => setCommands(owner, [command('a', { run: second, disabledReason: 'No.' })]));
    expect(list.result.current).not.toBe(before);
    act(() => setCommands(owner, []));
    expect(list.result.current).toEqual([]);
  });

  it("forwards a two-step command to its owner's latest choices, and does not run it by id", () => {
    const first = vi.fn();
    const second = vi.fn();
    const chooser = (run: (id: string) => void, title: string): Command => ({
      id: 'pick',
      title: 'Pick',
      group: 'App',
      choose: { placeholder: 'Pick', choices: () => [{ id: 'a', title }], run },
    });
    setCommands(owner, [chooser(first, 'One')]);
    const listed = getCommands()[0]!;
    setCommands(owner, [chooser(second, 'Two')]);
    expect(listed.choose?.choices()).toEqual([{ id: 'a', title: 'Two' }]);
    listed.choose?.run('a');
    expect(second).toHaveBeenCalledWith('a');
    expect(first).not.toHaveBeenCalled();
    expect(runCommand('pick')).toBe(false);
  });
});
