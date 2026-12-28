import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useState } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { TooltipProvider } from '@/components/ui/tooltip';
import { CitationRenderingContext, toRendering } from '@/features/editor/lib/citation-rendering';
import {
  CITATION_DESELECT_EVENT,
  CITATION_SELECT_EVENT,
} from '@/features/editor/wysiwyg/citation-events';
import { useTextSurfaceStore } from '@/stores/text-surface-store';

import { CITATION_PEEK_DELAY_MS, CitationCard, type OpenCitation } from './citation-card';
import { MarkdownView } from './markdown-view';

const SID = 'vargo_1a2b3c4d';
const KEY = `kb_${SID}_page_3_1`;
const LONG_EXCERPT = 'First line of what the run read.\nSecond line.\nThird.\nFourth, the last.';
const RENDERING = toRendering({
  style: { id: 'apa', title: 'APA 7th edition', format: 'author-date' },
  language: 'en',
  clusters: {
    [KEY]: { markdown: '(Vargo, 2009, p. 3)', text: '(Vargo, 2009, p. 3)' },
  },
  bibliography: [
    {
      kbSourceId: SID,
      sourceId: 'src',
      label: '',
      markdown: 'Vargo, S. L. (2009). *Service science*.',
      text: 'Vargo, S. L. (2009). Service science.',
      status: 'verified',
    },
  ],
  unresolved: [],
});
const EVIDENCE = new Map([[KEY, { key: KEY, excerpt: LONG_EXCERPT, checks: [] }]]);

function Harness({
  markdown,
  onShowSources = () => {},
  version = 0,
  writeChip = true,
}: {
  markdown: string;
  onShowSources?: () => void;
  /** A new one draws the text anew: new chip elements, as a new rendering does. */
  version?: number;
  /** A Write view chip beside the text (a span the keyboard selects). */
  writeChip?: boolean;
}) {
  const [root, setRoot] = useState<HTMLElement | null>(null);
  const [pinned, setPinned] = useState<OpenCitation | null>(null);
  return (
    <TooltipProvider>
      <CitationRenderingContext.Provider value={RENDERING}>
        <div ref={setRoot}>
          <MarkdownView
            key={version}
            markdown={markdown}
            onCitationClick={(signature, offset) => setPinned({ signature, offset })}
          />
          {writeChip ? <span data-cite-signature={KEY} data-testid="write-chip" /> : null}
        </div>
        <button type="button">Outside</button>
        <CitationCard
          root={root}
          citationsById={new Map()}
          sourceNames={new Map()}
          rendering={RENDERING}
          evidenceByKey={EVIDENCE as never}
          pinned={pinned}
          onUnpin={(closed) => setPinned((current) => (current === closed ? null : current))}
          onShowSources={onShowSources}
        />
      </CitationRenderingContext.Provider>
    </TooltipProvider>
  );
}

const chips = () => screen.getAllByTestId(`citation-chip-${KEY}`);
const chip = () => chips()[0]!;
const cards = () => document.querySelectorAll('[data-citation-card]');
const select = () =>
  act(() => {
    screen
      .getByTestId('write-chip')
      .dispatchEvent(new CustomEvent(CITATION_SELECT_EVENT, { bubbles: true }));
  });
const pastTheDelay = () =>
  act(() => new Promise((resolve) => setTimeout(resolve, CITATION_PEEK_DELAY_MS + 50)));

afterEach(() => useTextSurfaceStore.setState({ toolbar: false, pinned: false, form: false }));

describe('CitationCard: it peeks', () => {
  it('on keyboard focus after a short delay, reading the chip as the style renders it', async () => {
    const user = userEvent.setup();
    render(<Harness markdown={`Claim [${KEY}].`} />);
    expect(chip()).toHaveTextContent('(Vargo, 2009, p. 3)');

    await user.tab();
    expect(chip()).toHaveFocus();
    // Not at once: the reader only passing over a chip gets nothing.
    expect(screen.queryByRole('tooltip')).toBeNull();
    const peek = await screen.findByRole('tooltip');
    expect(peek).toHaveTextContent('Vargo, S. L. (2009). Service science.');
    expect(peek.querySelector('em')).toHaveTextContent('Service science');
    expect(peek).toHaveTextContent('p. 3');
    expect(chip()).toHaveAttribute('aria-describedby', peek.id);
    // It never takes focus, and its actions are not reachable while it peeks.
    expect(chip()).toHaveFocus();
    expect(screen.queryByRole('button', { name: 'Close' })).toBeNull();

    await user.tab();
    await waitFor(() => expect(screen.queryByRole('tooltip')).toBeNull());
    expect(chip()).not.toHaveAttribute('aria-describedby');
  });

  it("when the keyboard brings the Write view's selection onto a citation atom", async () => {
    render(<Harness markdown="No citation here." />);
    fireEvent.keyDown(document.body, { key: 'ArrowRight' });
    select();
    expect(await screen.findByRole('tooltip')).toHaveTextContent('Service science');
    act(() => {
      screen
        .getByTestId('write-chip')
        .dispatchEvent(new CustomEvent(CITATION_DESELECT_EVENT, { bubbles: true }));
    });
    await waitFor(() => expect(screen.queryByRole('tooltip')).toBeNull());
  });

  // The owner's iPad (2026-12-27): no hover surface for a finger.
  it('for a resting mouse or pen; a finger passing over shows nothing', async () => {
    render(<Harness markdown={`Claim [${KEY}].`} />);
    fireEvent.pointerOver(chip(), { pointerType: 'touch' });
    await pastTheDelay();
    expect(cards()).toHaveLength(0);

    fireEvent.pointerOver(chip(), { pointerType: 'pen' });
    expect(await screen.findByRole('tooltip')).toBeInTheDocument();
    fireEvent.pointerOut(chip(), { pointerType: 'pen' });
    await waitFor(() => expect(cards()).toHaveLength(0));

    fireEvent.pointerOver(chip(), { pointerType: 'mouse' });
    expect(await screen.findByRole('tooltip')).toBeInTheDocument();
  });

  it('closes on a press elsewhere and on scroll; a chip about to peek that is pressed never does', async () => {
    render(<Harness markdown={`Claim [${KEY}].`} />);
    fireEvent.pointerOver(chip(), { pointerType: 'mouse' });
    expect(await screen.findByRole('tooltip')).toBeInTheDocument();
    fireEvent.pointerDown(screen.getByRole('button', { name: 'Outside' }), {
      pointerType: 'mouse',
    });
    await waitFor(() => expect(cards()).toHaveLength(0));

    fireEvent.pointerOut(chip(), { pointerType: 'mouse' });
    fireEvent.pointerOver(chip(), { pointerType: 'mouse' });
    expect(await screen.findByRole('tooltip')).toBeInTheDocument();
    fireEvent.scroll(window);
    await waitFor(() => expect(cards()).toHaveLength(0));

    fireEvent.pointerOut(chip(), { pointerType: 'mouse' });
    fireEvent.pointerOver(chip(), { pointerType: 'pen' });
    fireEvent.pointerDown(chip(), { pointerType: 'pen' }); // a pen's tap, not its hover
    await pastTheDelay();
    expect(cards()).toHaveLength(0);
  });

  it('shows nothing for focus or a selection a tap or a click brought', async () => {
    render(<Harness markdown={`Claim [${KEY}].`} />);
    fireEvent.pointerDown(document.body, { pointerType: 'touch' });
    act(() => chip().focus());
    select();
    await pastTheDelay();
    expect(cards()).toHaveLength(0);

    act(() => screen.getByRole('button', { name: 'Outside' }).focus());
    fireEvent.keyDown(document.body, { key: 'Tab' });
    act(() => chip().focus());
    expect(await screen.findByRole('tooltip')).toBeInTheDocument();
  });
});

describe('CitationCard: one surface (issue #485)', () => {
  it('a click pins the card that peeked, in place: the same element, now a dialog with focus', async () => {
    const user = userEvent.setup();
    render(<Harness markdown={`Claim [${KEY}].`} />);
    await user.hover(chip());
    const peek = await screen.findByRole('tooltip');
    // Clamped while it peeks: the whole excerpt only once pinned.
    expect(peek.querySelector('blockquote')).toHaveClass('line-clamp-3');

    await user.click(chip());
    const card = await screen.findByRole('dialog', { name: '(Vargo, 2009, p. 3)' });
    expect(card).toBe(peek);
    expect(cards()).toHaveLength(1);
    expect(screen.queryByRole('tooltip')).toBeNull();
    await waitFor(() => expect(card).toHaveFocus());
    expect(card.querySelector('blockquote')).not.toHaveClass('line-clamp-3');
    expect(card).toHaveTextContent('Fourth, the last.');
    expect(chip()).toHaveAttribute('aria-expanded', 'true');
    expect(chip()).toHaveAttribute('aria-controls', card.id);
    expect(chip()).not.toHaveAttribute('aria-describedby');

    // Its actions are there now; hovering the chip again or another one opens nothing else.
    expect(screen.getByRole('button', { name: 'Show in the sources' })).toBeVisible();
    fireEvent.pointerOver(screen.getByTestId('write-chip'), { pointerType: 'mouse' });
    await pastTheDelay();
    expect(cards()).toHaveLength(1);
    expect(useTextSurfaceStore.getState().pinned).toBe(true);
  });

  it('Escape closes it and gives focus back to the chip, which does not peek again', async () => {
    const user = userEvent.setup();
    render(<Harness markdown={`Claim [${KEY}].`} />);
    await user.tab();
    await screen.findByRole('tooltip');
    await user.keyboard('{Enter}');
    const card = await screen.findByRole('dialog');
    await waitFor(() => expect(card).toHaveFocus());

    await user.keyboard('{Escape}');
    await waitFor(() => expect(cards()).toHaveLength(0));
    await waitFor(() => expect(chip()).toHaveFocus());
    expect(chip()).not.toHaveAttribute('aria-expanded');
    await pastTheDelay();
    expect(cards()).toHaveLength(0);
    expect(useTextSurfaceStore.getState().pinned).toBe(false);
  });

  it('a click outside closes it and leaves focus where the click put it', async () => {
    const user = userEvent.setup();
    render(<Harness markdown={`Claim [${KEY}].`} />);
    await user.click(chip());
    await screen.findByRole('dialog');
    await user.click(screen.getByRole('button', { name: 'Outside' }));
    await waitFor(() => expect(cards()).toHaveLength(0));
    expect(screen.getByRole('button', { name: 'Outside' })).toHaveFocus();
  });

  it('a click on another chip pins that one: still one card', async () => {
    const user = userEvent.setup();
    render(<Harness markdown={`First [${KEY}]. Second [${KEY}].`} />);
    await user.click(chips()[0]!);
    await screen.findByRole('dialog');
    await user.click(chips()[1]!);
    await waitFor(() => expect(chips()[1]).toHaveAttribute('aria-expanded', 'true'));
    expect(chips()[0]).not.toHaveAttribute('aria-expanded');
    expect(cards()).toHaveLength(1);
    expect(screen.getByRole('dialog')).toBeInTheDocument();
  });

  it('the book icon closes it, opens the sources and gives focus back to the chip', async () => {
    const user = userEvent.setup();
    const onShowSources = vi.fn();
    render(<Harness markdown={`Claim [${KEY}].`} onShowSources={onShowSources} />);
    await user.tab();
    await user.keyboard('{Enter}');
    await screen.findByRole('dialog');
    await user.tab(); // the book icon
    expect(screen.getByRole('button', { name: 'Show in the sources' })).toHaveFocus();
    await user.keyboard('{Enter}');
    expect(onShowSources).toHaveBeenCalledOnce();
    await waitFor(() => expect(cards()).toHaveLength(0));
    await waitFor(() => expect(chip()).toHaveFocus());
  });

  it('moved to another chip with focus still in it (Safari, a tap), Escape focuses that chip', async () => {
    const user = userEvent.setup();
    render(<Harness markdown={`First [${KEY}]. Second [${KEY}].`} />);
    await user.click(chips()[0]!);
    const card = await screen.findByRole('dialog');
    await waitFor(() => expect(card).toHaveFocus());
    // A click that does not move focus (Safari does not focus a pressed button).
    fireEvent.click(chips()[1]!);
    await waitFor(() => expect(chips()[1]).toHaveAttribute('aria-expanded', 'true'));
    expect(card).toHaveFocus();
    await user.keyboard('{Escape}');
    await waitFor(() => expect(cards()).toHaveLength(0));
    await waitFor(() => expect(chips()[1]).toHaveFocus());
  });

  it('keeps its Escape: nothing under it (the margin sheet, the editor) acts on it', async () => {
    const user = userEvent.setup();
    const below = vi.fn();
    document.addEventListener('keydown', below);
    render(<Harness markdown={`Claim [${KEY}].`} />);
    await user.click(chip());
    await screen.findByRole('dialog');
    await user.keyboard('{Escape}');
    await waitFor(() => expect(cards()).toHaveLength(0));
    expect(below).not.toHaveBeenCalled();
    document.removeEventListener('keydown', below);
  });

  it('follows its chip to the element a new rendering replaces it with', async () => {
    const user = userEvent.setup();
    const { rerender } = render(<Harness markdown={`Claim [${KEY}].`} writeChip={false} />);
    await user.click(chip());
    const card = await screen.findByRole('dialog');
    const before = chip();
    rerender(<Harness markdown={`Claim [${KEY}].`} version={1} writeChip={false} />);
    await waitFor(() => expect(chip()).not.toBe(before));
    await waitFor(() => expect(chip()).toHaveAttribute('aria-expanded', 'true'));
    expect(screen.getByRole('dialog')).toBe(card);
    // Gone from the text altogether: let go, and it does not come back with a later chip.
    rerender(<Harness markdown="No citation now." version={2} writeChip={false} />);
    await waitFor(() => expect(cards()).toHaveLength(0));
    rerender(<Harness markdown={`Claim [${KEY}].`} version={3} writeChip={false} />);
    await pastTheDelay();
    expect(cards()).toHaveLength(0);
  });

  it('follows its chip while the text scrolls and closes once the chip is out of view', async () => {
    type Entry = { isIntersecting: boolean; target: Element };
    const watched: ((entries: Entry[]) => void)[] = [];
    vi.stubGlobal(
      'IntersectionObserver',
      class {
        constructor(callback: (entries: Entry[]) => void) {
          watched.push(callback);
        }
        observe() {}
        disconnect() {}
      },
    );
    const user = userEvent.setup();
    render(<Harness markdown={`Claim [${KEY}].`} />);
    await user.click(chip());
    await screen.findByRole('dialog');
    act(() => watched.at(-1)!([{ isIntersecting: true, target: chip() }]));
    expect(cards()).toHaveLength(1);
    act(() => watched.at(-1)!([{ isIntersecting: false, target: chip() }]));
    await waitFor(() => expect(cards()).toHaveLength(0));
    // Not left in a card out of sight: focus is back on the chip.
    await waitFor(() => expect(chip()).toHaveFocus());
    vi.unstubAllGlobals();
  });

  it('gives way to the selection toolbar: a peek closes and none opens while it shows', async () => {
    render(<Harness markdown={`Claim [${KEY}].`} />);
    fireEvent.pointerOver(chip(), { pointerType: 'mouse' });
    expect(await screen.findByRole('tooltip')).toBeInTheDocument();
    act(() => useTextSurfaceStore.setState({ toolbar: true }));
    await waitFor(() => expect(cards()).toHaveLength(0));
    fireEvent.pointerOut(chip(), { pointerType: 'mouse' });
    fireEvent.pointerOver(chip(), { pointerType: 'mouse' });
    await pastTheDelay();
    expect(cards()).toHaveLength(0);
    // Gone, not waiting underneath: the toolbar going does not bring it back.
    act(() => useTextSurfaceStore.setState({ toolbar: false }));
    expect(cards()).toHaveLength(0);
  });
});
