import { history, undo } from '@codemirror/commands';
import { commonmarkLanguage } from '@codemirror/lang-markdown';
import { LanguageSupport } from '@codemirror/language';
import { EditorSelection, EditorState } from '@codemirror/state';
import { EditorView } from '@codemirror/view';
import { describe, expect, it } from 'vitest';

import type { FormatId } from './format-ids';
import {
  citeAt,
  linkDestination,
  linkTo,
  relink,
  runSourceFormat,
  sourceFormat,
  sourceFormatState,
} from './source-format';

/**
 * Documents are written with the selection in them: `‸` a caret, `«...»` a selection (anchor at
 * `«`, head at `»`).
 */
function stateOf(marked: string): EditorState {
  const caret = marked.indexOf('‸');
  let doc: string;
  let selection: EditorSelection;
  if (caret >= 0) {
    doc = marked.replace('‸', '');
    selection = EditorSelection.single(caret);
  } else {
    const from = marked.indexOf('«');
    const to = marked.indexOf('»') - 1;
    doc = marked.replace('«', '').replace('»', '');
    selection = EditorSelection.single(from, to);
  }
  return EditorState.create({
    doc,
    selection,
    extensions: [new LanguageSupport(commonmarkLanguage), history()],
  });
}

function marked(state: EditorState): string {
  const { from, to, empty } = state.selection.main;
  const doc = state.doc.toString();
  if (empty) return `${doc.slice(0, from)}‸${doc.slice(from)}`;
  return `${doc.slice(0, from)}«${doc.slice(from, to)}»${doc.slice(to)}`;
}

const CTX = { firstHeadingLevel: 2 };

function apply(doc: string, id: FormatId, ctx = CTX): string | null {
  const state = stateOf(doc);
  const spec = sourceFormat(state, id, ctx);
  return spec ? marked(state.update(spec).state) : null;
}

const pressed = (doc: string, ctx = CTX) => [...sourceFormatState(stateOf(doc), ctx).active].sort();

describe('Source view inline marks', () => {
  it.each([
    ['editor.bold', '**'],
    ['editor.italic', '*'],
    ['editor.code', '`'],
  ] as const)('%s wraps the selection, and the selection inside takes it off again', (id, m) => {
    const on = apply('Some «words» here.', id);
    expect(on).toBe(`Some ${m}«words»${m} here.`);
    expect(pressed(on!)).toContain(id);
    expect(apply(on!, id)).toBe('Some «words» here.');
  });

  it('puts the markers in with the caret between them when nothing is selected', () => {
    expect(apply('Some ‸ here.', 'editor.bold')).toBe('Some **‸** here.');
    expect(apply('Some ‸ here.', 'editor.math')).toBe('Some $‸$ here.');
  });

  it('takes the markers off with the caret anywhere inside', () => {
    expect(apply('A **bo‸ld** word', 'editor.bold')).toBe('A bo‸ld word');
    expect(apply('A *it‸alic* word', 'editor.italic')).toBe('A it‸alic word');
    expect(apply('A `co‸de` word', 'editor.code')).toBe('A co‸de word');
  });

  it('leaves the spaces at the ends of the selection outside the markers', () => {
    expect(apply('Some« words »here.', 'editor.bold')).toBe('Some **«words»** here.');
  });

  it('wraps each line of a selection over several lines', () => {
    expect(apply('«First line\nsecond line»', 'editor.italic')).toBe(
      '*«First line*\n*second line»*',
    );
  });

  it('does not format inside code', () => {
    expect(apply('```\nco‸de\n```', 'editor.bold')).toBeNull();
    expect(sourceFormatState(stateOf('```\nco‸de\n```'), CTX).can.has('editor.bold')).toBe(false);
  });

  it('shows bold and italic together when both are around the caret', () => {
    expect(pressed('A ***bo‸th*** word')).toEqual(
      expect.arrayContaining(['editor.bold', 'editor.italic']),
    );
  });
});

describe('Source view inline marks: round trips and structure', () => {
  it('a second press takes the marks off every line again', () => {
    const once = apply('«a\nb»', 'editor.bold');
    expect(once).toBe('**«a**\n**b»**');
    expect(pressed(once!)).toContain('editor.bold');
    expect(apply(once!, 'editor.bold')).toBe('«a\nb»');
    const italic = apply('«a\nb»', 'editor.italic');
    expect(apply(italic!, 'editor.italic')).toBe('«a\nb»');
  });

  it('a second press with nothing selected takes the empty pair out', () => {
    for (const id of ['editor.bold', 'editor.italic', 'editor.code', 'editor.math'] as const) {
      const once = apply('a‸ b', id);
      expect(apply(once!, id), id).toBe('a‸ b');
    }
  });

  it('wraps the text after a line prefix, never the prefix', () => {
    expect(apply('«- a\n- b»', 'editor.bold')).toBe('- **«a**\n- **b»**');
    expect(apply('«## Title»', 'editor.italic')).toBe('## *«Title»*');
    expect(apply('«> quoted»', 'editor.bold')).toBe('> **«quoted»**');
  });

  it('leaves code, formulas and tables alone in a selection over all of them', () => {
    const doc = '«## Title\n\nText.\n\n```\ncode\n```\n\n$$\nx\n$$\n\n| a | b |\n\n- item»';
    expect(apply(doc, 'editor.italic')).toBe(
      '## *«Title*\n\n*Text.*\n\n```\ncode\n```\n\n$$\nx\n$$\n\n| a | b |\n\n- *item»*',
    );
  });

  it('puts no mark in a formula, and no formula in a display formula', () => {
    expect(apply('$a«b»c$', 'editor.bold')).toBeNull();
    expect(apply('$$\nx‸\n$$', 'editor.math')).toBeNull();
    expect(apply('a «b`c» d', 'editor.code')).toBeNull();
    expect(apply('a «b$c» d', 'editor.math')).toBeNull();
  });

  it('takes inline code off several lines again', () => {
    const once = apply('«a\nb»', 'editor.code');
    expect(once).toBe('`«a`\n`b»`');
    expect(apply(once!, 'editor.code')).toBe('«a\nb»');
  });

  it('marks only the lines that lack the mark', () => {
    expect(apply('«**a**\nb»', 'editor.bold')).toBe('«**a**\n**b»**');
    expect(apply('«a* b»', 'editor.italic')).toBeNull();
  });

  it('leaves the text line of a setext heading alone', () => {
    expect(apply('Title‸\n---', 'editor.heading1')).toBeNull();
  });

  it('puts a placeholder formula on an empty line, not a display fence', () => {
    expect(apply('‸', 'editor.math')).toBe('$«x»$');
  });
});

describe('Source view inline formula', () => {
  it('wraps, and takes off from inside', () => {
    const on = apply('Energy «E = mc^2» here.', 'editor.math');
    expect(on).toBe('Energy $«E = mc^2»$ here.');
    expect(pressed(on!)).toContain('editor.math');
    expect(apply('Energy $E = m‸c^2$ here.', 'editor.math')).toBe('Energy E = m‸c^2 here.');
  });

  it('is not a formula over several lines (that is a display formula)', () => {
    expect(apply('«a\nb»', 'editor.math')).toBeNull();
  });

  it('does not take a display formula for an inline one', () => {
    expect(pressed('$$\nx‸\n$$')).not.toContain('editor.math');
  });
});

describe('Source view display formula', () => {
  it('puts the selected line between fences of their own', () => {
    expect(apply('Before\n«x^2»\nAfter', 'editor.displayMath')).toBe(
      'Before\n$$\n«x^2»\n$$\nAfter',
    );
  });

  it('splits the line around a selection in its middle', () => {
    expect(apply('so «x^2» holds', 'editor.displayMath')).toBe('so \n$$\n«x^2»\n$$\n holds');
  });

  it('inserts an empty formula with the caret in it', () => {
    expect(apply('‸', 'editor.displayMath')).toBe('$$\n‸\n$$');
  });

  it('takes the fences off with the caret inside, and reads a one-line formula as one', () => {
    expect(apply('a\n\n$$\nx‸^2\n$$\n\nb', 'editor.displayMath')).toBe('a\n\nx‸^2\n\nb');
    expect(pressed('$$\nx‸\n$$')).toContain('editor.displayMath');
    expect(apply('$$x‸^2$$', 'editor.displayMath')).toBe('«x^2»');
  });
});

describe('Source view headings', () => {
  // The section's heading 1 is `###` here (a section two levels down).
  const ctx = { firstHeadingLevel: 3 };

  it("sets the section's heading level, and the same heading again gives the paragraph back", () => {
    const on = apply('Intro‸ text', 'editor.heading1', ctx);
    expect(on).toBe('### Intro‸ text');
    expect(sourceFormatState(stateOf(on!), ctx).heading).toBe(1);
    expect(apply(on!, 'editor.heading1', ctx)).toBe('Intro‸ text');
    expect(apply('#### Sub‸', 'editor.heading1', ctx)).toBe('### Sub‸');
    expect(apply('#### Sub‸', 'editor.paragraph', ctx)).toBe('Sub‸');
  });

  it('offers no level the section cannot have', () => {
    expect(apply('Text‸', 'editor.heading5', ctx)).toBe('###### Text‸');
    expect(apply('Text‸', 'editor.heading1', { firstHeadingLevel: 7 })).toBeNull();
  });

  it('never puts a heading in a list or a quote', () => {
    expect(apply('- item‸', 'editor.heading1', ctx)).toBeNull();
    expect(apply('> quote‸', 'editor.heading1', ctx)).toBeNull();
    expect(sourceFormatState(stateOf('- item‸'), ctx).heading).toBeNull();
  });

  it('makes every selected line a heading', () => {
    expect(apply('«One\nTwo»', 'editor.heading2', ctx)).toBe('«#### One\n#### Two»');
  });
});

describe('Source view blocks around formulas, tables and lists', () => {
  it('puts no heading, list or quote into a formula or a table', () => {
    for (const id of ['editor.heading1', 'editor.bulletList', 'editor.quote'] as const) {
      expect(apply('$$\nx‸\n$$', id), id).toBeNull();
      expect(apply('| a‸ | b |\n| --- | --- |', id), id).toBeNull();
    }
    expect(apply('| a‸ | b |\n| --- | --- |', 'editor.displayMath')).toBeNull();
  });

  it('makes no display formula in a list or a quote, or over a paragraph break', () => {
    expect(apply('- «item»', 'editor.displayMath')).toBeNull();
    expect(apply('> «x»', 'editor.displayMath')).toBeNull();
    expect(apply('«p1\n\np2»', 'editor.displayMath')).toBeNull();
  });

  it('puts a heading on an empty line, ready to type', () => {
    expect(apply('a\n\n‸', 'editor.heading1', { firstHeadingLevel: 3 })).toBe('a\n\n### ‸');
  });

  it('reads an indented heading as one, and a setext underline as nothing to format', () => {
    expect(apply('  ## T‸', 'editor.heading1', { firstHeadingLevel: 2 })).toBe('T‸');
    expect(apply('  ## T‸', 'editor.heading2', { firstHeadingLevel: 2 })).toBe('### T‸');
    expect(apply('«Title\n===»', 'editor.bulletList')).toBeNull();
  });

  it('numbers each level of a list on its own', () => {
    expect(apply('«a\n  - b\n  - c\nd»', 'editor.orderedList')).toBe(
      '«1. a\n  1. b\n  2. c\n2. d»',
    );
  });

  it('takes a quote off its lazily continued lines too', () => {
    expect(apply('«> a\nb»', 'editor.quote')).toBe('«a\nb»');
  });
});

describe('Source view lists and quotes', () => {
  it('makes the selected lines a list, numbered from one, and takes it off again', () => {
    const on = apply('«One\nTwo\nThree»', 'editor.orderedList');
    expect(on).toBe('«1. One\n2. Two\n3. Three»');
    expect(pressed(on!)).toContain('editor.orderedList');
    expect(apply(on!, 'editor.orderedList')).toBe('«One\nTwo\nThree»');
  });

  it('turns one kind of list into the other', () => {
    expect(apply('«- One\n- Two»', 'editor.orderedList')).toBe('«1. One\n2. Two»');
  });

  it('puts a marker on an empty line with the caret after it', () => {
    expect(apply('‸', 'editor.bulletList')).toBe('- ‸');
  });

  it('never wraps a heading in a list or quote', () => {
    expect(apply('## Title‸', 'editor.bulletList')).toBeNull();
    expect(apply('## Title‸', 'editor.quote')).toBeNull();
  });

  it('quotes every line, blank ones too, so the quote stays one', () => {
    const on = apply('«One\n\nTwo»', 'editor.quote');
    expect(on).toBe('«> One\n>\n> Two»');
    expect(pressed(on!)).toContain('editor.quote');
    expect(apply(on!, 'editor.quote')).toBe('«One\n\nTwo»');
  });

  it('keeps a list inside a quote in the quote', () => {
    expect(apply('> it‸em', 'editor.bulletList')).toBe('> - it‸em');
  });
});

describe('Source view table, link and citation', () => {
  it('puts a table after the paragraph with its first cell selected', () => {
    expect(apply('Para‸graph\n\nNext', 'editor.table')).toBe(
      'Paragraph\n\n| «Column» | Column |\n| --- | --- |\n|  |  |\n\nNext',
    );
    expect(apply('Text\n‸\nMore', 'editor.table')).toBe(
      'Text\n\n| «Column» | Column |\n| --- | --- |\n|  |  |\n\nMore',
    );
  });

  it('links the selection, the address as text without one, and changes or removes a link', () => {
    const state = stateOf('See «this» page');
    const { from, to } = state.selection.main;
    const on = marked(state.update(linkTo(state, from, to, 'https://example.org')).state);
    expect(on).toBe('See [«this»](https://example.org) page');
    expect(pressed(on)).toContain('editor.link');
    const linked = stateOf('See [th‸is](https://example.org) page');
    const at = linked.selection.main.from;
    expect(linked.update(relink(linked, at, 'https://other.org')!).state.doc.toString()).toBe(
      'See [this](https://other.org) page',
    );
    expect(marked(linked.update(relink(linked, at, '')!).state)).toBe('See «this» page');
    for (const doc of ['See [th‸is][ref] page\n\n[ref]: https://a.org', 'See [th‸is]() page']) {
      const ref = stateOf(doc);
      const next = ref.update(relink(ref, ref.selection.main.from, 'https://b.org')!).state;
      expect(next.doc.toString()).toContain('[this](https://b.org) page');
    }
    const empty = stateOf('See ‸ page');
    const pos = empty.selection.main.from;
    expect(marked(empty.update(linkTo(empty, pos, pos, 'https://example.org')).state)).toBe(
      'See [«https://example.org»](https://example.org) page',
    );
  });

  it('writes an address with a space or a parenthesis so the link still ends where it should', () => {
    expect(linkDestination('https://a.org/x y)z')).toBe('<https://a.org/x y)z>');
    expect(linkDestination('https://a.org/<b>')).toBe('https://a.org/%3Cb%3E');
    const state = stateOf('«see»');
    const out = state.update(linkTo(state, 0, 3, 'https://a.org/x y')).state;
    expect(pressed(marked(out))).toContain('editor.link');
  });

  it('takes no citation or figure reference for a link', () => {
    expect(pressed('a claim [kb_s‸rc_page_3].')).not.toContain('editor.link');
    const cite = stateOf('see [fig:f‸1] here');
    expect(relink(cite, cite.selection.main.from, 'https://b.org')).toBeNull();
    // ...and no mark, link or citation goes inside one.
    expect(apply('a [kb_s‸rc] b', 'editor.bold')).toBeNull();
    expect(sourceFormatState(stateOf('a [kb_s‸rc] b'), CTX).can.has('editor.cite')).toBe(false);
  });

  it('cites after the selection with a space where the engine needs one', () => {
    const state = stateOf('a claim‸(see)');
    const at = state.selection.main.to;
    expect(marked(state.update(citeAt(state, at, '[kb_x]')).state)).toBe('a claim [kb_x]‸ (see)');
  });

  it('puts a table after the paragraph, before a code fence that follows it', () => {
    expect(apply('para‸\n```\ncode\n\nmore\n```', 'editor.table')).toBe(
      'para\n\n| «Column» | Column |\n| --- | --- |\n|  |  |\n\n```\ncode\n\nmore\n```',
    );
  });
});

describe('Source view undo and redo', () => {
  it('can undo once something was formatted', () => {
    let state = stateOf('Some «words» here.');
    expect(sourceFormatState(state, CTX).can.has('editor.undo')).toBe(false);
    state = state.update(sourceFormat(state, 'editor.bold', CTX)!).state;
    expect(sourceFormatState(state, CTX).can.has('editor.undo')).toBe(true);
    let next = state;
    undo({ state, dispatch: (tr) => (next = tr.state) });
    expect(next.doc.toString()).toBe('Some words here.');
    expect(sourceFormatState(next, CTX).can.has('editor.redo')).toBe(true);
  });

  it('undoes a formatting change in one step, leaving the typing before it', () => {
    const view = new EditorView({ state: stateOf('Some words‸') });
    view.dispatch({ changes: { from: 10, insert: ' here' }, userEvent: 'input.type' });
    view.dispatch({ selection: EditorSelection.single(5, 10) });
    expect(runSourceFormat(view, 'editor.bold', CTX)).toBe(true);
    expect(view.state.doc.toString()).toBe('Some **words** here');
    undo(view);
    expect(view.state.doc.toString()).toBe('Some words here');
    view.destroy();
  });
});
