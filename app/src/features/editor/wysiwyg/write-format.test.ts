import { afterEach, describe, expect, it, vi } from 'vitest';

import type { FormatId } from '@/features/editor/format/format-ids';

import type { ControllerProps } from './controller';
import { mount, type Harness } from './test-harness';

let harness: Harness | null = null;

afterEach(() => {
  harness?.destroy();
  harness = null;
});

/** A Write view over `text` with `needle` selected (or the caret at its start, `caret: true`). */
function open(
  text: string,
  needle: string,
  {
    caret = false,
    offset = 0,
    ...overrides
  }: Partial<ControllerProps> & { caret?: boolean; offset?: number } = {},
): Harness {
  harness = mount(text, overrides);
  const at = text.indexOf(needle);
  if (at < 0) throw new Error(`no ${needle}`);
  harness.controller.select(at + offset, caret ? at + offset : at + needle.length);
  return harness;
}

/** The source after the last edit. */
function source(h: Harness): string {
  const calls = vi.mocked(h.props.onChange).mock.calls;
  return calls.length ? calls[calls.length - 1]![0] : h.props.value;
}

const format = (h: Harness, id: FormatId) => h.controller.format(id);
const active = (h: Harness) => h.controller.formatState().active;

describe('Write view formatting from the toolbar', () => {
  it.each([
    ['editor.bold', '**'],
    ['editor.italic', '*'],
    ['editor.code', '`'],
  ] as const)('%s toggles on the selection and shows pressed while in it', (id, m) => {
    const h = open('Some words here.\n', 'words');
    expect(active(h).has(id)).toBe(false);
    expect(format(h, id)).toBe(true);
    expect(source(h)).toBe(`Some ${m}words${m} here.\n`);
    expect(active(h).has(id)).toBe(true);
    format(h, id);
    expect(source(h)).toBe('Some words here.\n');
    expect(active(h).has(id)).toBe(false);
  });

  it('is pressed with the caret inside bold text, and with nothing selected arms the mark', () => {
    const h = open('A **bold** word and more.\n', 'bold', { caret: true, offset: 2 });
    expect(active(h).has('editor.bold')).toBe(true);
    h.controller.select(20, 20);
    expect(active(h).has('editor.bold')).toBe(false);
    format(h, 'editor.bold');
    expect(active(h).has('editor.bold')).toBe(true);
  });

  it("sets the section's own heading levels, and offers none it cannot have", () => {
    const h = open('Intro text.\n', 'Intro', { caret: true, firstHeadingLevel: 3 });
    expect(h.controller.formatState().heading).toBe(0);
    format(h, 'editor.heading1');
    expect(source(h)).toBe('### Intro text.\n');
    expect(h.controller.formatState().heading).toBe(1);
    expect(active(h).has('editor.heading1')).toBe(true);
    format(h, 'editor.heading1');
    expect(source(h)).toBe('Intro text.\n');
    harness!.destroy();
    const bottom = open('Text.\n', 'Text', { caret: true, firstHeadingLevel: 7 });
    expect(bottom.controller.formatState().can.has('editor.heading1')).toBe(false);
  });

  it('makes the selected paragraphs one list and shows it; no heading inside it', () => {
    const h = open('One\n\nTwo\n', 'One');
    h.controller.select(0, 8);
    format(h, 'editor.bulletList');
    expect(source(h)).toBe('- One\n- Two\n');
    expect(active(h).has('editor.bulletList')).toBe(true);
    expect(h.controller.formatState().can.has('editor.heading1')).toBe(false);
    format(h, 'editor.orderedList');
    expect(source(h)).toBe('1. One\n2. Two\n');
  });

  it('quotes and unquotes', () => {
    const h = open('A thought.\n', 'thought', { caret: true });
    format(h, 'editor.quote');
    expect(source(h)).toBe('> A thought.\n');
    expect(active(h).has('editor.quote')).toBe(true);
    format(h, 'editor.quote');
    expect(source(h)).toBe('A thought.\n');
  });
});

describe('Write view formulas and tables', () => {
  it('makes the selected text a formula, and a selected formula text again', () => {
    const h = open('Energy E = mc^2 here.\n', 'E = mc^2');
    format(h, 'editor.math');
    expect(source(h)).toBe('Energy $E = mc^2$ here.\n');
    expect(active(h).has('editor.math')).toBe(true);
    format(h, 'editor.math');
    expect(source(h)).toBe('Energy E = mc^2 here.\n');
  });

  it('keeps the spaces at the ends of the selection outside the formula; no formula over a $', () => {
    const h = open('the word next\n', 'word ');
    format(h, 'editor.math');
    expect(source(h)).toBe('the $word$ next\n');
    harness!.destroy();
    const dollar = open('costs $5 now\n', '$5');
    expect(dollar.controller.formatState().can.has('editor.math')).toBe(false);
  });

  it('with nothing selected puts a placeholder formula in and opens Source on it', () => {
    const h = open('Energy  here.\n', '  here', { caret: true, offset: 1 });
    format(h, 'editor.math');
    expect(source(h)).toBe('Energy $x$ here.\n');
    expect(h.props.onEditInSource).toHaveBeenLastCalledWith({ from: 8, to: 9 });
  });

  it('splits a paragraph around a selection made a display formula', () => {
    const h = open('So x^2 holds.\n', 'x^2');
    format(h, 'editor.displayMath');
    expect(source(h)).toContain('$$\nx^2\n$$');
    expect(source(h)).toMatch(/^So\s*\n/);
    expect(source(h)).toMatch(/\n\s*holds\.\n$/);
    expect(active(h).has('editor.displayMath')).toBe(true);
  });

  it('inserts a display formula after the block with nothing selected and opens Source on it', () => {
    const h = open('Para.\n', 'Para', { caret: true });
    format(h, 'editor.displayMath');
    const text = source(h);
    expect(text).toBe('Para.\n\n$$\nx\n$$\n');
    const at = text.indexOf('$$\nx') + 3;
    expect(h.props.onEditInSource).toHaveBeenLastCalledWith({ from: at, to: at + 1 });
  });

  it('inserts a table after the block and opens Source on its first cell', () => {
    const h = open('Para.\n', 'Para', { caret: true });
    format(h, 'editor.table');
    const text = source(h);
    expect(text).toBe('Para.\n\n| Column | Column |\n| --- | --- |\n|  |  |\n');
    const at = text.indexOf('| Column') + 2;
    expect(h.props.onEditInSource).toHaveBeenLastCalledWith({ from: at, to: at + 6 });
  });
});

describe('Write view formatting state', () => {
  it('offers nothing while read-only', () => {
    const h = open('Some words.\n', 'words', { readOnly: true });
    expect(h.controller.formatState().can.size).toBe(0);
    expect(format(h, 'editor.bold')).toBe(false);
  });

  it('offers undo once something changed, and tells its listeners of every change', () => {
    const h = open('Some words.\n', 'words');
    const listener = vi.fn();
    h.controller.subscribe(listener);
    expect(h.controller.formatState().can.has('editor.undo')).toBe(false);
    format(h, 'editor.bold');
    expect(listener).toHaveBeenCalled();
    expect(h.controller.formatState().can.has('editor.undo')).toBe(true);
    format(h, 'editor.undo');
    expect(source(h)).toBe('Some words.\n');
    expect(h.controller.formatState().can.has('editor.redo')).toBe(true);
  });

  it('asks for an address with nothing selected and puts it in as a link', async () => {
    const h = open('See  here.\n', '  here', { caret: true, offset: 1 });
    format(h, 'editor.link');
    await Promise.resolve();
    await Promise.resolve();
    expect(source(h)).toBe('See [https://linked.example](https://linked.example) here.\n');
  });
});
