import { undo } from 'prosemirror-history';
import { TextSelection } from 'prosemirror-state';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { lastChange, mount, press, type, type Harness } from './test-harness';

const SID = 'a3f1c2d4_e5f6_7890_abcd_ef0123456789_maglio_pdf_1a2b3c4d';

let harness: Harness | null = null;
afterEach(() => {
  harness?.destroy();
  harness = null;
});

/** A picker that answers with `marker` (or cancels with `null`) once asked. */
function picker(marker: string | null) {
  return vi.fn(() => Promise.resolve(marker));
}

function caretAtEnd(h: Harness) {
  const end = h.view.state.doc.content.size - 1;
  h.view.dispatch(h.view.state.tr.setSelection(TextSelection.create(h.view.state.doc, end)));
}

async function settled() {
  await new Promise((resolve) => setTimeout(resolve, 0));
}

describe('citing a source from the Write view', () => {
  it('`[@` opens the picker and the chosen marker replaces what was typed', async () => {
    const requestCitation = picker(`[kb_${SID}_page_12]`);
    harness = mount('Service systems are basic.', { requestCitation });
    caretAtEnd(harness);
    type(harness.view, ' [@');
    expect(requestCitation).toHaveBeenCalledTimes(1);
    await settled();
    expect(lastChange(harness.props)).toBe(`Service systems are basic. [kb_${SID}_page_12]`);
    const atoms: string[] = [];
    harness.view.state.doc.descendants((node) => {
      if (node.type.name === 'atom_inline') atoms.push(node.attrs['kind'] as string);
    });
    expect(atoms).toEqual(['citation']);
  });

  it('a marker glued to a word gets a space, so the engine reads it', async () => {
    harness = mount('basic', { requestCitation: picker(`[kb_${SID}]`) });
    caretAtEnd(harness);
    type(harness.view, '[@');
    await settled();
    expect(lastChange(harness.props)).toBe(`basic [kb_${SID}]`);
  });

  it('citations side by side, or before a parenthesis, stay apart so the engine reads each', async () => {
    harness = mount('A claim (see below).', { requestCitation: picker(`[kb_${SID}]`) });
    const parenthesis = 'A claim '.length + 1;
    harness.view.dispatch(
      harness.view.state.tr.setSelection(TextSelection.create(harness.view.state.doc, parenthesis)),
    );
    expect(press(harness.view, 'k', { ctrl: true, alt: true })).toBe(true);
    await settled();
    expect(lastChange(harness.props)).toBe(`A claim [kb_${SID}] (see below).`);
    expect(press(harness.view, 'k', { ctrl: true, alt: true })).toBe(true);
    await settled();
    expect(lastChange(harness.props)).toBe(`A claim [kb_${SID}] [kb_${SID}] (see below).`);
  });

  it('no citation right before a citation, a link or after an exclamation mark', async () => {
    harness = mount(`Wow! See [link](https://x.example) and [kb_${SID}].`, {
      requestCitation: picker(`[kb_${SID}_page_2]`),
    });
    const at = (offset: number) =>
      harness!.view.dispatch(
        harness!.view.state.tr.setSelection(TextSelection.create(harness!.view.state.doc, offset)),
      );
    at('Wow!'.length + 1);
    press(harness.view, 'k', { ctrl: true, alt: true });
    await settled();
    expect(lastChange(harness.props)).toMatch(/^Wow! \[kb_[^\]]+_page_2\] See /);
    const doc = harness.view.state.doc;
    let linkStart = -1;
    doc.descendants((node, pos) => {
      if (linkStart < 0 && node.marks.some((mark) => mark.type.name === 'link')) linkStart = pos;
    });
    at(linkStart);
    press(harness.view, 'k', { ctrl: true, alt: true });
    await settled();
    expect(lastChange(harness.props)).toMatch(/_page_2\] \[link\]\(https:\/\/x\.example\)/);
  });

  it('a citation right before another one is kept apart from it', async () => {
    harness = mount(`A [kb_${SID}].`, { requestCitation: picker(`[kb_${SID}_page_9]`) });
    harness.view.dispatch(
      harness.view.state.tr.setSelection(TextSelection.create(harness.view.state.doc, 3)),
    );
    press(harness.view, 'k', { ctrl: true, alt: true });
    await settled();
    expect(lastChange(harness.props)).toBe(`A [kb_${SID}_page_9] [kb_${SID}].`);
  });

  it('a selection that ends in code takes no citation', () => {
    const requestCitation = picker(`[kb_${SID}]`);
    harness = mount('Text `code` more.', { requestCitation });
    harness.view.dispatch(
      harness.view.state.tr.setSelection(TextSelection.create(harness.view.state.doc, 2, 8)),
    );
    expect(press(harness.view, 'k', { ctrl: true, alt: true })).toBe(false);
    expect(requestCitation).not.toHaveBeenCalled();
  });

  it('a selection stays: the citation goes after it', async () => {
    harness = mount('Keep this.', { requestCitation: picker(`[kb_${SID}]`) });
    harness.view.dispatch(
      harness.view.state.tr.setSelection(TextSelection.create(harness.view.state.doc, 1, 10)),
    );
    expect(press(harness.view, 'k', { ctrl: true, alt: true })).toBe(true);
    await settled();
    expect(lastChange(harness.props)).toBe(`Keep this [kb_${SID}].`);
  });

  it('Escape leaves the typed characters; undo takes a citation back out', async () => {
    harness = mount('Text.', { requestCitation: picker(null) });
    caretAtEnd(harness);
    type(harness.view, ' [@');
    await settled();
    expect(lastChange(harness.props)).toBe('Text. [@');

    harness.destroy();
    harness = mount('Text.', { requestCitation: picker(`[kb_${SID}]`) });
    caretAtEnd(harness);
    type(harness.view, ' [@');
    await settled();
    expect(lastChange(harness.props)).toBe(`Text. [kb_${SID}]`);
    undo(harness.view.state, harness.view.dispatch);
    expect(lastChange(harness.props)).not.toContain('kb_');
  });

  it('Ctrl+Shift+B (and the old Ctrl+Alt+K) opens the picker at the caret; without sources nothing happens', async () => {
    const requestCitation = picker(`[kb_${SID}]`);
    harness = mount('Text.', { requestCitation });
    caretAtEnd(harness);
    expect(press(harness.view, 'b', { ctrl: true, shift: true })).toBe(true);
    await settled();
    expect(lastChange(harness.props)).toBe(`Text.[kb_${SID}]`);
    expect(press(harness.view, 'k', { ctrl: true, alt: true })).toBe(true);
    await settled();
    expect(requestCitation).toHaveBeenCalledTimes(2);

    harness.destroy();
    harness = mount('Text.');
    caretAtEnd(harness);
    type(harness.view, '[@');
    expect(lastChange(harness.props)).toBe('Text.[@');
  });

  it('never in code, nor when the editor is read-only', () => {
    const requestCitation = picker(`[kb_${SID}]`);
    harness = mount('```\nx\n```', { requestCitation });
    harness.view.dispatch(
      harness.view.state.tr.setSelection(TextSelection.create(harness.view.state.doc, 2)),
    );
    type(harness.view, '[@');
    expect(requestCitation).not.toHaveBeenCalled();
    harness.destroy();
    harness = mount('Text.', { requestCitation, readOnly: true });
    expect(harness.controller.cite()).toBe(false);
  });
});
