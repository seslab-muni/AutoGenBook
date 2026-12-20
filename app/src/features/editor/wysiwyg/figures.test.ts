import { NodeSelection } from 'prosemirror-state';
import { afterEach, describe, expect, it } from 'vitest';

import { EditorController } from './controller';
import { AtomHost } from './node-views';
import { parseDocument } from './parse';
import {
  lastChange,
  makeProps,
  mount,
  posOf,
  press,
  select,
  type,
  type Harness,
} from './test-harness';

let harness: Harness | null = null;
afterEach(() => {
  harness?.destroy();
  harness = null;
});

const open = (text: string) => {
  harness = mount(text);
  return harness;
};

function atoms(text: string) {
  const out: { type: string; kind: string; label: string; source: string }[] = [];
  parseDocument(text).doc.descendants((node) => {
    if (node.type.name === 'atom_block' || node.type.name === 'atom_inline') {
      out.push({
        type: node.type.name,
        kind: node.attrs['kind'] as string,
        label: node.attrs['label'] as string,
        source: node.attrs['source'] as string,
      });
    }
  });
  return out;
}

describe('figures in the Write view (issue #187)', () => {
  it('reads a placement paragraph as a figure atom and references as inline atoms', () => {
    expect(atoms('Intro [fig:a] here.\n\n![A cap](fig:a)\n\n[fig:b] starts.\n')).toEqual([
      { type: 'atom_inline', kind: 'figref', label: 'a', source: '[fig:a]' },
      { type: 'atom_block', kind: 'figure', label: 'A cap', source: '![A cap](fig:a)' },
      { type: 'atom_inline', kind: 'figref', label: '^b', source: '[fig:b]' },
    ]);
  });

  it('reads a citation glued to a reference as a citation', () => {
    expect(
      atoms('A [kb_x_page_1][fig:a] and [fig:b][kb_y_page_2].\n').map((atom) => atom.kind),
    ).toEqual(['citation', 'figref', 'figref', 'citation']);
  });

  it('keeps citations on either side of a reference apart', () => {
    expect(
      atoms('A [kb_s_page_1_1] [fig:a] [kb_s_page_2_1] b.\n').map((atom) => atom.kind),
    ).toEqual(['citation', 'figref', 'citation']);
  });

  it('keeps an image with text around it, and an ordinary picture, as before', () => {
    expect(atoms('Look ![x](fig:a) here.\n\n![y](pic.png)\n').map((atom) => atom.kind)).toEqual([
      'image',
      'image',
    ]);
  });

  it('leaves the text byte-identical when text around figures is edited', () => {
    const text = 'One [fig:a].\n\n![Cap [@k]](fig:a)\n\nTwo.\n';
    const h = open(text);
    select(h.view, posOf(h.view, 'Two', 3));
    type(h.view, '!');
    expect(lastChange(h.props)).toBe('One [fig:a].\n\n![Cap [@k]](fig:a)\n\nTwo!.\n');
  });

  it('places a figure after the current block and refers to it at the caret', () => {
    const h = open('First paragraph.\n\nSecond.\n');
    select(h.view, posOf(h.view, 'First', 5));
    expect(h.controller.insertFigure('fig_s_page_1_1', '')).toBe(true);
    expect(lastChange(h.props)).toBe('First paragraph.\n\n![](fig:fig_s_page_1_1)\n\nSecond.\n');
    expect(h.view.state.selection).toBeInstanceOf(NodeSelection);

    select(h.view, posOf(h.view, 'Second', 6));
    expect(h.controller.insertFigureReference('fig_s_page_1_1')).toBe(true);
    expect(lastChange(h.props)).toBe(
      'First paragraph.\n\n![](fig:fig_s_page_1_1)\n\nSecond[fig:fig_s_page_1_1].\n',
    );
  });

  it('puts a figure in place of an empty paragraph', () => {
    const h = open('Text.\n');
    select(h.view, h.view.state.doc.content.size - 1);
    h.controller.insertFigure('k', 'Cap');
    expect(lastChange(h.props)).toBe('Text.\n\n![Cap](fig:k)\n');
  });

  it('edits the caption in the placement', () => {
    const h = open('Before.\n\n![Old](fig:k)\n\nAfter.\n');
    const pos = posOf(h.view, 'After') - 2;
    const node = h.view.state.doc.nodeAt(pos)!;
    expect(node.attrs['kind']).toBe('figure');
    h.controller.setFigureCaption(pos, 'New caption');
    expect(lastChange(h.props)).toBe('Before.\n\n![New caption](fig:k)\n\nAfter.\n');
  });

  it('removes a selected figure with Backspace', () => {
    const h = open('Before.\n\n![Cap](fig:k)\n\nAfter.\n');
    const pos = posOf(h.view, 'After') - 2;
    h.view.dispatch(h.view.state.tr.setSelection(NodeSelection.create(h.view.state.doc, pos)));
    press(h.view, 'Backspace');
    expect(lastChange(h.props)).toBe('Before.\n\nAfter.\n');
  });

  it('capitalises a reference once a sentence ends before it, without touching the text', () => {
    const h = open('See [fig:k] here.\n');
    const label = () => {
      let found = '';
      h.view.state.doc.descendants((node) => {
        if (node.attrs['kind'] === 'figref') found = node.attrs['label'] as string;
      });
      return found;
    };
    expect(label()).toBe('k');
    select(h.view, posOf(h.view, 'See ', 3));
    type(h.view, '.');
    expect(lastChange(h.props)).toBe('See. [fig:k] here.\n');
    expect(label()).toBe('^k');
  });

  it('marks a bare reference as printed in parentheses and a repeat as not printed, as the book', () => {
    expect(
      atoms('Economics sees growth [fig:k]. Science too [fig:k]. As in [fig:k], yes.\n'),
    ).toEqual([
      { type: 'atom_inline', kind: 'figref', label: '(k', source: '[fig:k]' },
      { type: 'atom_inline', kind: 'figref', label: '~k', source: '[fig:k]' },
      { type: 'atom_inline', kind: 'figref', label: 'k', source: '[fig:k]' },
    ]);
  });

  it('leaves the flag of a reference in a list item as parsed', () => {
    const h = open('Intro.\n\n- x [fig:a]\n- [fig:b] item\n');
    select(h.view, posOf(h.view, 'Intro', 5));
    type(h.view, '!');
    const labels: string[] = [];
    h.view.state.doc.descendants((node) => {
      if (node.attrs['kind'] === 'figref') labels.push(node.attrs['label'] as string);
    });
    expect(labels).toEqual(['a', 'b']);
  });

  it('places a new figure after a selected one', () => {
    const h = open('Before.\n\n![A](fig:a)\n\nAfter.\n');
    const pos = posOf(h.view, 'After') - 2;
    h.view.dispatch(h.view.state.tr.setSelection(NodeSelection.create(h.view.state.doc, pos)));
    h.controller.insertFigure('b', 'B');
    expect(lastChange(h.props)).toBe('Before.\n\n![A](fig:a)\n\n![B](fig:b)\n\nAfter.\n');
  });

  it('keeps a typed reference a reference', () => {
    const h = open('See .\n');
    select(h.view, posOf(h.view, 'See ', 4));
    type(h.view, '[fig:k]');
    expect(lastChange(h.props)).toBe('See [fig:k].\n');
  });
});

describe('a figure inside a list item', () => {
  it('is drawn from the figure endpoints, not as a file URL', () => {
    const h = mount('- item ![Cap](fig:k) text\n');
    harness = h;
    const atom = h.view.dom.querySelector('[data-md-kind="image"]')!;
    expect(atom.querySelector('img')).toBeNull();
  });
});

describe('figure atoms and their controls', () => {
  const selectFigure = (h: Harness) => {
    const pos = posOf(h.view, 'After') - 2;
    h.view.dispatch(h.view.state.tr.setSelection(NodeSelection.create(h.view.state.doc, pos)));
    return h.view.dom.querySelector<HTMLElement>('[data-md-kind="figure"]')!;
  };

  it('writes nothing when the caption is applied unchanged', () => {
    const h = open('Before.\n\n![Cap [kb_x]](fig:k)\n\nAfter.\n');
    const pos = posOf(h.view, 'After') - 2;
    h.controller.setFigureCaption(pos, 'Cap [kb_x]');
    h.controller.setFigureCaption(pos, '  Cap  ');
    expect(h.props.onChange).not.toHaveBeenCalled();
  });

  it('leaves Enter on a control inside the atom to the control, and opens Source otherwise', () => {
    const h = open('Before.\n\n![Cap](fig:k)\n\nAfter.\n');
    const atom = selectFigure(h);
    const button = document.createElement('button');
    atom.querySelector('.md-atom-body')!.append(button);

    const onButton = new KeyboardEvent('keydown', {
      key: 'Enter',
      bubbles: true,
      cancelable: true,
    });
    button.dispatchEvent(onButton);
    expect(h.props.onEditInSource).not.toHaveBeenCalled();
    expect(onButton.defaultPrevented).toBe(false);

    h.view.dom.dispatchEvent(
      new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true }),
    );
    expect(h.props.onEditInSource).toHaveBeenCalled();
  });

  it("names a placement without a caption by the figure's own", () => {
    const host = new AtomHost();
    const container = document.createElement('div');
    document.body.append(container);
    const controller = new EditorController(container, makeProps('![](fig:k)\n\nText.\n'), host);
    const atom = container.querySelector('[data-md-kind="figure"]')!;
    expect(atom).toHaveAttribute('aria-label', expect.stringMatching(/^Figure: no caption\./));
    host.setFigureCaptions(new Map([['k', 'Growth of services']]));
    expect(atom).toHaveAttribute(
      'aria-label',
      expect.stringMatching(/^Figure: Growth of services\./),
    );
    controller.destroy();
    container.remove();
  });
});
