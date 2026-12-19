import { act, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useState } from 'react';
import { describe, expect, it } from 'vitest';

import { TooltipProvider } from '@/components/ui/tooltip';
import { CitationRenderingContext, toRendering } from '@/features/editor/lib/citation-rendering';
import { CITATION_SELECT_EVENT } from '@/features/editor/wysiwyg/citation-events';

import { CitationPopover } from './citation-popover';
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

function Harness({ markdown }: { markdown: string }) {
  const [root, setRoot] = useState<HTMLElement | null>(null);
  return (
    <TooltipProvider>
      <CitationRenderingContext.Provider value={RENDERING}>
        <div ref={setRoot}>
          <MarkdownView markdown={markdown} />
          <span data-cite-signature={`kb_${SID}_page_3_1`} data-testid="write-chip" />
        </div>
        <CitationPopover
          root={root}
          citationsById={new Map()}
          sourceNames={new Map()}
          rendering={RENDERING}
        />
      </CitationRenderingContext.Provider>
    </TooltipProvider>
  );
}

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

  it("opens when the Write view's selection lands on a citation atom", async () => {
    render(<Harness markdown="No citation here." />);
    act(() => {
      screen
        .getByTestId('write-chip')
        .dispatchEvent(new CustomEvent(CITATION_SELECT_EVENT, { bubbles: true }));
    });
    expect(await screen.findByRole('tooltip')).toHaveTextContent('Service science');
  });
});
