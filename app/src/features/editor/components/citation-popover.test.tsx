import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useState } from 'react';
import { describe, expect, it } from 'vitest';

import { TooltipProvider } from '@/components/ui/tooltip';
import { CitationRenderingContext, toRendering } from '@/features/editor/lib/citation-rendering';
import {
  CITATION_DESELECT_EVENT,
  CITATION_SELECT_EVENT,
} from '@/features/editor/wysiwyg/citation-events';

import { CITATION_POPOVER_DELAY_MS, CitationPopover } from './citation-popover';
import { MarkdownView } from './markdown-view';

const SID = 'vargo_1a2b3c4d';
const RENDERING = toRendering({
  style: { id: 'apa', title: 'APA 7th edition', format: 'author-date' },
  language: 'en',
  clusters: {
    [`kb_${SID}_page_3_1`]: { markdown: '(Vargo, 2009, p. 3)', text: '(Vargo, 2009, p. 3)' },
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

function Harness({ markdown, suppressed = false }: { markdown: string; suppressed?: boolean }) {
  const [root, setRoot] = useState<HTMLElement | null>(null);
  return (
    <TooltipProvider>
      <CitationRenderingContext.Provider value={RENDERING}>
        <div ref={setRoot}>
          <MarkdownView markdown={markdown} />
          <span data-cite-signature={`kb_${SID}_page_3_1`} data-testid="write-chip" />
        </div>
        <button type="button">Outside</button>
        <CitationPopover
          root={root}
          citationsById={new Map()}
          sourceNames={new Map()}
          rendering={RENDERING}
          suppressed={suppressed}
        />
      </CitationRenderingContext.Provider>
    </TooltipProvider>
  );
}

const chip = () => screen.getByTestId(`citation-chip-kb_${SID}_page_3_1`);
const select = () =>
  act(() => {
    screen
      .getByTestId('write-chip')
      .dispatchEvent(new CustomEvent(CITATION_SELECT_EVENT, { bubbles: true }));
  });
const pastTheDelay = () =>
  act(() => new Promise((resolve) => setTimeout(resolve, CITATION_POPOVER_DELAY_MS + 50)));

describe('CitationPopover', () => {
  it('reads the chip as the style renders it, and opens on keyboard focus after a short delay', async () => {
    const user = userEvent.setup();
    render(<Harness markdown={`Claim [kb_${SID}_page_3_1].`} />);
    const chip = screen.getByTestId(`citation-chip-kb_${SID}_page_3_1`);
    expect(chip).toHaveTextContent('(Vargo, 2009, p. 3)');

    await user.tab();
    expect(chip).toHaveFocus();
    // Not at once: the reader only passing over a chip gets no popover.
    expect(screen.queryByRole('tooltip')).toBeNull();
    const tooltip = await screen.findByRole('tooltip');
    expect(tooltip).toHaveTextContent('Vargo, S. L. (2009). Service science.');
    expect(tooltip.querySelector('em')).toHaveTextContent('Service science');
    expect(tooltip).toHaveTextContent('p. 3');
    expect(chip).toHaveAttribute('aria-describedby', tooltip.id);
    // It never takes focus.
    expect(chip).toHaveFocus();

    await user.tab();
    await waitFor(() => expect(screen.queryByRole('tooltip')).toBeNull());
    expect(chip).not.toHaveAttribute('aria-describedby');
  });

  it("opens when the keyboard brings the Write view's selection onto a citation atom", async () => {
    render(<Harness markdown="No citation here." />);
    fireEvent.keyDown(document.body, { key: 'ArrowRight' });
    select();
    expect(await screen.findByRole('tooltip')).toHaveTextContent('Service science');
  });

  // The owner's iPad (2026-12-27): a tap opened the evidence dialog and this preview on top of it.
  describe('a preview is for a pointer that can hover', () => {
    it('a resting mouse or pen previews; a finger passing over does not', async () => {
      render(<Harness markdown={`Claim [kb_${SID}_page_3_1].`} />);
      fireEvent.pointerOver(chip(), { pointerType: 'touch' });
      await pastTheDelay();
      expect(screen.queryByRole('tooltip')).toBeNull();

      fireEvent.pointerOver(chip(), { pointerType: 'pen' });
      expect(await screen.findByRole('tooltip')).toBeInTheDocument();
      fireEvent.pointerOut(chip(), { pointerType: 'pen' });
      await waitFor(() => expect(screen.queryByRole('tooltip')).toBeNull());

      fireEvent.pointerOver(chip(), { pointerType: 'mouse' });
      expect(await screen.findByRole('tooltip')).toBeInTheDocument();
    });

    it('a press closes the preview and cancels one about to show', async () => {
      render(<Harness markdown={`Claim [kb_${SID}_page_3_1].`} />);
      fireEvent.pointerOver(chip(), { pointerType: 'mouse' });
      expect(await screen.findByRole('tooltip')).toBeInTheDocument();
      // The click that opens the dialog: the pointer still rests on the chip.
      fireEvent.pointerDown(chip(), { pointerType: 'mouse' });
      await waitFor(() => expect(screen.queryByRole('tooltip')).toBeNull());

      fireEvent.pointerOut(chip(), { pointerType: 'mouse' });
      fireEvent.pointerOver(chip(), { pointerType: 'pen' });
      fireEvent.pointerDown(chip(), { pointerType: 'pen' }); // a pen's tap, not its hover
      await pastTheDelay();
      expect(screen.queryByRole('tooltip')).toBeNull();
    });

    it('focus or a selection that a tap or a click brought shows nothing', async () => {
      render(<Harness markdown={`Claim [kb_${SID}_page_3_1].`} />);
      // A tap that focuses the chip (Chrome on Android) or selects the atom (the Write view).
      fireEvent.pointerDown(chip(), { pointerType: 'touch' });
      act(() => chip().focus());
      select();
      await pastTheDelay();
      expect(screen.queryByRole('tooltip')).toBeNull();

      // The keyboard again: a preview.
      act(() => screen.getByRole('button', { name: 'Outside' }).focus());
      fireEvent.keyDown(document.body, { key: 'Tab' });
      act(() => chip().focus());
      expect(await screen.findByRole('tooltip')).toBeInTheDocument();
    });

    it('closes while the evidence dialog is open, and shows nothing then', async () => {
      const { rerender } = render(<Harness markdown="No citation here." />);
      fireEvent.keyDown(document.body, { key: 'ArrowRight' });
      select();
      expect(await screen.findByRole('tooltip')).toBeInTheDocument();
      rerender(<Harness markdown="No citation here." suppressed />);
      expect(screen.queryByRole('tooltip')).toBeNull();
      act(() => {
        screen
          .getByTestId('write-chip')
          .dispatchEvent(new CustomEvent(CITATION_DESELECT_EVENT, { bubbles: true }));
      });
      select();
      await pastTheDelay();
      expect(screen.queryByRole('tooltip')).toBeNull();

      // One about to show when the dialog opened (Space pressed within the delay) never shows.
      rerender(<Harness markdown="No citation here." />);
      select();
      rerender(<Harness markdown="No citation here." suppressed />);
      await pastTheDelay();
      expect(screen.queryByRole('tooltip')).toBeNull();
    });

    it('closes when focus leaves the text for another surface (the palette, a dialog)', async () => {
      render(<Harness markdown="No citation here." />);
      fireEvent.keyDown(document.body, { key: 'ArrowRight' });
      select();
      expect(await screen.findByRole('tooltip')).toBeInTheDocument();
      // The Write view's atom keeps the selection; focus leaves the editor (not the chip).
      fireEvent.focusOut(screen.getByTestId('write-chip').parentElement!, {
        relatedTarget: screen.getByRole('button', { name: 'Outside' }),
      });
      await waitFor(() => expect(screen.queryByRole('tooltip')).toBeNull());
    });
  });
});
