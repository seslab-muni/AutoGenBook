import { afterEach, describe, expect, it, vi } from 'vitest';

import { ACTS_ON_TEXT, backToText, belongsToText } from './acts-on-text';

afterEach(() => {
  document.body.innerHTML = '';
});

describe('acts-on-text (issue #506)', () => {
  it('counts the text and what is marked as acting on it, nothing else', () => {
    document.body.innerHTML = `<div id="text"><span id="word">w</span></div><div id="row" ${Object.keys(ACTS_ON_TEXT)[0]}><button id="bold">B</button></div><button id="out">x</button>`;
    const text = document.getElementById('text');
    expect(belongsToText(document.getElementById('word'), text)).toBe(true);
    expect(belongsToText(document.getElementById('bold'), text)).toBe(true);
    expect(belongsToText(document.getElementById('out'), text)).toBe(false);
    expect(belongsToText(null, text)).toBe(false);
  });

  it('gives focus back to the text after a form closed, not when it went elsewhere', () => {
    document.body.innerHTML = `<form ${Object.keys(ACTS_ON_TEXT)[0]}><input id="field" /></form><button id="next">n</button>`;
    const focus = vi.fn();
    document.getElementById('field')!.focus();
    backToText(focus);
    expect(focus).toHaveBeenCalledTimes(1);
    (document.activeElement as HTMLElement).blur();
    backToText(focus);
    expect(focus).toHaveBeenCalledTimes(2);
    document.getElementById('next')!.focus();
    backToText(focus);
    expect(focus).toHaveBeenCalledTimes(2);
  });
});
