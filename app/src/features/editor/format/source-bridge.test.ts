import { commonmarkLanguage } from '@codemirror/lang-markdown';
import { LanguageSupport } from '@codemirror/language';
import { EditorState } from '@codemirror/state';
import { EditorView, runScopeHandlers } from '@codemirror/view';
import { afterEach, describe, expect, it } from 'vitest';

import { SourceFormatBridge } from './source-bridge';

let view: EditorView | null = null;

afterEach(() => {
  view?.destroy();
  view = null;
});

function open(doc: string, bridge: SourceFormatBridge): EditorView {
  view = new EditorView({
    state: EditorState.create({
      doc,
      selection: { anchor: 0, head: doc.indexOf(' ') },
      extensions: [new LanguageSupport(commonmarkLanguage), bridge.extension],
    }),
    parent: document.body,
  });
  bridge.attach(view);
  return view;
}

const ctrl = (key: string) =>
  new KeyboardEvent('keydown', { key, ctrlKey: true, bubbles: true, cancelable: true });

describe('the Source view bridge', () => {
  it('runs the formatting command of a key in a Markdown section', () => {
    const bridge = new SourceFormatBridge();
    const v = open('Some words', bridge);
    expect(runScopeHandlers(v, ctrl('b'), 'editor')).toBe(true);
    expect(v.state.doc.toString()).toBe('**Some** words');
    expect(bridge.target.state().active.has('editor.bold')).toBe(true);
  });

  it('leaves the keys to CodeMirror in a LaTeX section, and offers nothing there', () => {
    const bridge = new SourceFormatBridge();
    bridge.configure({ firstHeadingLevel: 2 }, false, false);
    const v = open('Some words', bridge);
    expect(runScopeHandlers(v, ctrl('b'), 'editor')).toBe(false);
    expect(v.state.doc.toString()).toBe('Some words');
    expect(bridge.target.state().can.size).toBe(0);
    expect(bridge.target.run('editor.bold')).toBe(false);
  });
});
