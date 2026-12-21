import { describe, expect, it } from 'vitest';

import { Slice } from 'prosemirror-model';

import { markdownSlice } from './clipboard';
import { mapTracked, trackedFrom } from './editor-highlights';
import { pastedHeadings } from './formatting';
import {
  agrees,
  atSource,
  dump,
  makeDriver,
  pressKey,
  setSelection,
  typeText,
  type Driver,
} from './core-driver';

/**
 * A driver over `text` with the caret (or the selection) at the source offsets of `needle`; no
 * needle: in the empty paragraph after the last block.
 */
function open(
  text: string,
  needle = '',
  { offset = 0, length = 0, firstHeadingLevel = 1 } = {},
): Driver {
  const driver = makeDriver(text, { firstHeadingLevel });
  if (needle === '') {
    setSelection(driver.core, driver.core.doc.content.size - 1);
    return driver;
  }
  const at = text.indexOf(needle);
  if (at < 0) throw new Error(`no ${needle}`);
  setSelection(
    driver.core,
    atSource(driver.core, at + offset),
    length ? atSource(driver.core, at + offset + length) : undefined,
  );
  return driver;
}

const check = (driver: Driver) => {
  expect(agrees(driver.core), `${JSON.stringify(driver.core.text)}\n${dump(driver.core.doc)}`).toBe(
    true,
  );
};

/** A key with the platform's Mod (Ctrl here). */
const mod = (
  driver: Driver,
  key: string,
  extra: { shift?: boolean; alt?: boolean; keyCode?: number } = {},
) => pressKey(driver, key, { ctrl: true, ...extra });

const blocks = (driver: Driver) => dump(driver.core.doc);

describe('typed Markdown converts as it is typed', () => {
  const marks: [string, string, string][] = [
    ['**bold**', 'strong', '**bold**'],
    ['__bold__', 'strong', '**bold**'],
    ['*it*', 'em', '*it*'],
    ['_it_', 'em', '*it*'],
  ];
  for (const [typed, mark, written] of marks) {
    it(`${typed} becomes ${mark}, written ${written}; Backspace and Ctrl+Z give the characters back`, () => {
      for (const key of ['Backspace', 'z']) {
        const driver = open('Say\n', 'Say', { offset: 3 });
        typeText(driver, ` ${typed}`);
        expect(blocks(driver)).toContain(`{${mark}}`);
        expect(driver.core.text).toBe(`Say ${written}\n`);
        check(driver);
        const undone = key === 'z' ? mod(driver, 'z') : pressKey(driver, key);
        expect(undone.handled).toBe(true);
        expect(driver.core.text).toBe(`Say ${typed.replace(/[*_]/g, (c) => `\\${c}`)}\n`);
        expect(blocks(driver)).not.toContain(`{${mark}}`);
        check(driver);
      }
    });
  }

  const starts: [string, string, string][] = [
    ['# ', 'heading', '# Title'],
    ['### ', 'heading', '### Title'],
    ['1. ', 'ordered_list', '1. Title'],
    ['7) ', 'ordered_list', '7) Title'],
    ['- ', 'bullet_list', '- Title'],
    ['* ', 'bullet_list', '* Title'],
    ['+ ', 'bullet_list', '+ Title'],
    ['> ', 'blockquote', '> Title'],
  ];
  for (const [typed, node, written] of starts) {
    it(`${JSON.stringify(typed)} at the start of a paragraph makes a ${node}; Backspace and Ctrl+Z undo it`, () => {
      for (const key of ['Backspace', 'z']) {
        const driver = open('Intro.\n\nX', 'X', { length: 1 });
        typeText(driver, typed);
        expect(blocks(driver)).toContain(`${node}(`);
        typeText(driver, 'Title');
        expect(driver.core.text).toBe(`Intro.\n\n${written}`);
        check(driver);

        const again = open('Intro.\n\nX', 'X', { length: 1 });
        typeText(again, typed);
        const undone = key === 'z' ? mod(again, 'z') : pressKey(again, key);
        expect(undone.handled).toBe(true);
        expect(blocks(again)).not.toContain(`${node}(`);
        check(again);
      }
    });
  }

  it('a second Ctrl+Z after the one that undid a conversion goes on, never back to the conversion', () => {
    const driver = open('Say\n', 'Say', { offset: 3 });
    typeText(driver, ' **bold*');
    const typed = driver.core.text;
    typeText(driver, '*');
    mod(driver, 'z');
    expect(driver.core.text).toBe('Say \\*\\*bold\\*\\*\n');
    mod(driver, 'z');
    expect(driver.core.text).toBe(typed);
    expect(blocks(driver)).not.toContain('{strong}');
    // Redo gives the typed characters again, not the conversion.
    mod(driver, 'y');
    expect(driver.core.text).toBe('Say \\*\\*bold\\*\\*\n');
    check(driver);
  });

  it('_ inside a word stays text in any script', () => {
    for (const typed of [' příliš__x__', ' žluť_x_']) {
      const driver = open('Say\n', 'Say', { offset: 3 });
      typeText(driver, typed);
      expect(blocks(driver)).not.toMatch(/\{(strong|em)\}/);
      check(driver);
    }
  });

  it('heading levels sit below the section: # is the first level below it, deeper ones follow, capped at ######', () => {
    for (const [typed, level] of [
      ['# ', 3],
      ['## ', 4],
      ['#### ', 6],
      ['###### ', 6],
    ] as const) {
      const driver = open('', '', { firstHeadingLevel: 3 });
      typeText(driver, `${typed}Sub`);
      expect(driver.core.text).toBe(`${'#'.repeat(level)} Sub`);
      check(driver);
    }
  });

  it('a section with no heading level left keeps # as text', () => {
    const driver = open('', '', { firstHeadingLevel: 7 });
    typeText(driver, '# Sub');
    expect(blocks(driver)).not.toContain('heading');
    expect(driver.core.text).toBe('\\# Sub');
    check(driver);
  });

  const literal: [string, string][] = [
    ['prose with stars', '2 * 3 * 4 = 24'],
    ['snake case', 'call snake_case_words now'],
    ['a hashtag', '#hashtag'],
    ['a number mid-line', 'see 1. above'],
    ['a dash mid-line', 'a - b'],
    ['a quote mark mid-line', 'a > b'],
  ];
  for (const [what, typed] of literal) {
    it(`${what} stays text: ${typed}`, () => {
      const driver = open('', '');
      typeText(driver, typed);
      expect(blocks(driver)).toMatch(/^doc\(paragraph\("[^{]*"\)\)$/);
      check(driver);
    });
  }

  it('nothing converts inside a code block or a code span', () => {
    const fenced = open('```\ncode\n```\n', 'code');
    typeText(fenced, '# **x** - ');
    expect(fenced.core.text).toBe('```\n# **x** - code\n```\n');
    check(fenced);

    const span = open('Run `cmd` now\n', 'cmd', { offset: 1 });
    typeText(span, ' **x**');
    expect(blocks(span)).not.toContain('{strong}');
    check(span);
  });

  it('no heading inside a list item or a quote, and no list or quote around a heading', () => {
    for (const [text, needle] of [
      ['- item\n', 'item'],
      ['> quote\n', 'quote'],
    ] as const) {
      const driver = open(text, needle);
      typeText(driver, '# ');
      expect(blocks(driver)).not.toContain('heading');
      check(driver);
    }
    for (const typed of ['- ', '1. ', '> ']) {
      const driver = open('## Title\n', 'Title');
      typeText(driver, typed);
      expect(blocks(driver)).toMatch(/^doc\(heading\(/);
      check(driver);
    }
  });
});

describe('keyboard shortcuts', () => {
  it('Ctrl+B and Ctrl+I toggle on a selection', () => {
    const driver = open('Say hello now\n', 'hello', { length: 5 });
    expect(mod(driver, 'b').handled).toBe(true);
    expect(driver.core.text).toBe('Say **hello** now\n');
    expect(mod(driver, 'i').handled).toBe(true);
    expect(driver.core.text).toBe('Say ***hello*** now\n');
    mod(driver, 'b');
    mod(driver, 'i');
    expect(driver.core.text).toBe('Say hello now\n');
    check(driver);
  });

  it('Ctrl+Alt+1..6 set headings below the section, again takes it off, Ctrl+Alt+0 is a paragraph', () => {
    const driver = open('Text here\n', 'here', { firstHeadingLevel: 2 });
    for (let n = 1; n <= 5; n += 1) {
      expect(mod(driver, String(n), { alt: true }).handled).toBe(true);
      expect(driver.core.text).toBe(`${'#'.repeat(n + 1)} Text here\n`);
      check(driver);
    }
    // (Heading 5 and 6 are both ######: the same heading again takes it off.)
    expect(mod(driver, '6', { alt: true }).handled).toBe(true);
    expect(driver.core.text).toBe('Text here\n');
    mod(driver, '2', { alt: true });
    expect(driver.core.text).toBe('### Text here\n');
    expect(mod(driver, '0', { alt: true }).handled).toBe(true);
    expect(driver.core.text).toBe('Text here\n');
    expect(mod(driver, '0', { alt: true }).handled).toBe(false);
    check(driver);
  });

  it('Ctrl+Shift+1..6 / +0 (the defaults) set headings and a paragraph, on a US and a Czech keyboard', () => {
    // US: Shift on the digit row types a symbol (the digit's key code comes with it); Czech: the digit.
    const us = ['!', '@', '#', '$', '%', '^'];
    for (const [layout, keyOf] of [
      ['US', (n: number) => us[n - 1]!],
      ['Czech', (n: number) => String(n)],
    ] as const) {
      const driver = open('Text here\n', 'here', { firstHeadingLevel: 1 });
      for (let n = 1; n <= 6; n += 1) {
        expect(
          mod(driver, keyOf(n), { shift: true, keyCode: 48 + n }).handled,
          `${layout} ${n}`,
        ).toBe(true);
        expect(driver.core.text).toBe(`${'#'.repeat(n)} Text here\n`);
        check(driver);
      }
      expect(mod(driver, layout === 'US' ? ')' : '0', { shift: true, keyCode: 48 }).handled).toBe(
        true,
      );
      expect(driver.core.text).toBe('Text here\n');
    }
  });

  it('a heading shortcut on several paragraphs makes them all headings, and undo restores the source', () => {
    const text = 'One\n\nTwo\n\nThree\n';
    const driver = open(text, 'One', { length: text.indexOf('Two') + 1 });
    mod(driver, '2', { alt: true });
    expect(driver.core.text).toBe('## One\n\n## Two\n\nThree\n');
    expect(mod(driver, 'z').handled).toBe(true);
    expect(driver.core.text).toBe(text);
  });

  it('heading shortcuts do nothing in a list, a quote, or a section without heading levels', () => {
    for (const [text, needle, first] of [
      ['- item\n', 'item', 1],
      ['> quote\n', 'quote', 1],
      ['Text\n', 'Text', 7],
    ] as const) {
      const driver = open(text, needle, { firstHeadingLevel: first });
      expect(mod(driver, '1', { alt: true }).handled).toBe(false);
      expect(driver.core.text).toBe(text);
    }
  });

  it('Ctrl+Shift+8 / +7 make a bullet / numbered list, switch between them, and take it off again', () => {
    const driver = open('Point\n', 'Point');
    // (As a US keyboard sends them: the shifted character, and the digit's key code.)
    expect(mod(driver, '*', { shift: true, keyCode: 56 }).handled).toBe(true);
    expect(driver.core.text).toBe('- Point\n');
    expect(mod(driver, '&', { shift: true, keyCode: 55 }).handled).toBe(true);
    expect(driver.core.text).toBe('1. Point\n');
    check(driver);
    expect(mod(driver, '&', { shift: true, keyCode: 55 }).handled).toBe(true);
    expect(driver.core.text).toBe('Point\n');
    // (As a keyboard whose shifted digit row gives the digits, e.g. Czech.)
    expect(mod(driver, '8', { shift: true }).handled).toBe(true);
    expect(driver.core.text).toBe('- Point\n');
    check(driver);
  });

  it('a list shortcut on several paragraphs lists them all; undo is one step', () => {
    const text = 'Intro\n\nOne\n\nTwo\n';
    const driver = open(text, 'One', { length: text.indexOf('Two') + 1 - text.indexOf('One') });
    mod(driver, '8', { shift: true });
    expect(driver.core.text).toBe('Intro\n\n- One\n- Two\n');
    check(driver);
    mod(driver, 'z');
    expect(driver.core.text).toBe(text);
  });

  it('a list made next to a list of its kind continues it', () => {
    const driver = open('1. One\n\nTwo\n', 'Two');
    mod(driver, '7', { shift: true });
    expect(driver.core.text).toBe('1. One\n2. Two\n');
    check(driver);
    const kinds = open('- One\n\n1. Two\n', 'Two');
    mod(kinds, '8', { shift: true });
    expect(kinds.core.text).toBe('- One\n- Two\n');
    check(kinds);
  });

  it('typing straight after a shortcut is an undo step of its own (real grouping delay)', () => {
    const driver = makeDriver('Intro.\n\nX', { newGroupDelay: 500 });
    setSelection(driver.core, atSource(driver.core, 8), atSource(driver.core, 9));
    typeText(driver, 'T');
    mod(driver, '2', { alt: true });
    typeText(driver, 'itle');
    expect(driver.core.text).toBe('Intro.\n\n## Title');
    mod(driver, 'z');
    expect(driver.core.text).toBe('Intro.\n\n## T');
    mod(driver, 'z');
    expect(driver.core.text).toBe('Intro.\n\nT');
  });

  it('no list or quote around code', () => {
    for (const key of ['7', '8', '9']) {
      const driver = open('```\ncode\n```\n', 'code');
      expect(mod(driver, key, { shift: true }).handled).toBe(false);
      expect(driver.core.text).toBe('```\ncode\n```\n');
    }
  });

  it('no list or quote around a heading', () => {
    for (const key of ['7', '8', '9']) {
      const driver = open('## Title\n', 'Title');
      expect(mod(driver, key, { shift: true }).handled).toBe(false);
      expect(driver.core.text).toBe('## Title\n');
    }
  });

  it('Ctrl+Shift+9 quotes the paragraph and takes the quote off again', () => {
    const driver = open('Said so.\n', 'Said');
    expect(mod(driver, '(', { shift: true, keyCode: 57 }).handled).toBe(true);
    expect(driver.core.text).toBe('> Said so.\n');
    check(driver);
    expect(mod(driver, '9', { shift: true }).handled).toBe(true);
    expect(driver.core.text).toBe('Said so.\n');
    check(driver);
  });

  it('Enter in an empty list item or quote line leaves it', () => {
    const list = open('- one\n', 'one', { offset: 3 });
    pressKey(list, 'Enter');
    pressKey(list, 'Enter');
    typeText(list, 'after');
    expect(list.core.text).toBe('- one\n\nafter\n');
    check(list);

    const quote = open('> said\n', 'said', { offset: 4 });
    pressKey(quote, 'Enter');
    pressKey(quote, 'Enter');
    typeText(quote, 'after');
    expect(quote.core.text).toBe('> said\n\nafter\n');
    check(quote);
  });

  it('Tab nests and Shift+Tab un-nests in a list only', () => {
    const list = open('- one\n- two\n', 'two');
    expect(pressKey(list, 'Tab').handled).toBe(true);
    expect(list.core.text).toBe('- one\n  - two\n');
    expect(pressKey(list, 'Tab', { shift: true }).handled).toBe(true);
    expect(list.core.text).toBe('- one\n- two\n');
    const prose = open('Text\n', 'Text');
    expect(pressKey(prose, 'Tab').handled).toBe(false);
  });
});

describe('formatting keeps anchors, citations and formulas', () => {
  it('an anchored phrase keeps its text through heading, list, quote and bold shortcuts', () => {
    const text = 'See the key idea [@kb_a1] and $x^2$ here.\n';
    const driver = open(text, 'key idea', { length: 8 });
    const start = text.indexOf('key idea');
    let tracked = trackedFrom([{ id: 'a', kind: 'comment', start, end: start + 8 }], text.length);
    const keys: [string, { shift?: boolean; alt?: boolean }][] = [
      ['2', { alt: true }],
      ['2', { alt: true }],
      ['8', { shift: true }],
      ['8', { shift: true }],
      ['9', { shift: true }],
      ['9', { shift: true }],
    ];
    for (const [key, extra] of keys) {
      const { result } = mod(driver, key, extra);
      expect(result?.ok).toBe(true);
      if (result?.ok) tracked = mapTracked(tracked, result.changes);
      expect(driver.core.text.slice(tracked[0]!.start, tracked[0]!.end)).toBe('key idea');
      expect(driver.core.text).toContain('[@kb_a1] and $x^2$ here.');
      check(driver);
    }
    expect(driver.core.text).toBe(text);
  });
});

describe('pasted headings', () => {
  const levels = (slice: Slice) => {
    const out: string[] = [];
    slice.content.descendants((node) => {
      if (node.isTextblock)
        out.push(
          node.type.name === 'heading' ? `h${node.attrs['level'] as number}` : node.type.name,
        );
      return true;
    });
    return out;
  };

  it('keep a level the section has, move down to its first level otherwise', () => {
    const slice = markdownSlice('# Top\n\n### Mid\n\n###### Low\n\ntext');
    expect(levels(pastedHeadings(slice, () => 3))).toEqual(['h3', 'h3', 'h6', 'paragraph']);
  });

  it('are paragraphs inside a list or quote, and in a section without heading levels', () => {
    expect(levels(pastedHeadings(markdownSlice('> # Quoted\n\n- # Item'), () => 1))).toEqual([
      'paragraph',
      'paragraph',
    ]);
    expect(levels(pastedHeadings(markdownSlice('## Any'), () => 7))).toEqual(['paragraph']);
  });
});
