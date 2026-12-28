import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';

import type { Source, SourceFigure } from '@/api/types';
import type { FigureEnvironment } from '@/features/editor/hooks/use-figures';
import { CitationRenderingContext, NO_RENDERING } from '@/features/editor/lib/citation-rendering';
import { FiguresContext } from '@/features/editor/lib/figure-context';
import { figureWords } from '@/features/editor/lib/figures';
import { SEED_FIGURES } from '@/mocks/fixtures';
import { useTextSurfaceStore } from '@/stores/text-surface-store';

import { MarkdownView } from './markdown-view';

const [FIRST, SECOND] = SEED_FIGURES as [SourceFigure, SourceFigure];
const SOURCE = {
  id: FIRST.sourceId,
  name: 'Lamport_1982_ByzantineGenerals.pdf',
  kbSourceId: 'lamport_1982_byzantinegenerals_pdf_1a2b3c4d',
  ownWork: false,
} as Source;

function environment(overrides: Partial<FigureEnvironment> = {}): FigureEnvironment {
  return {
    projectId: 'p1',
    words: figureWords('cs'),
    numbers: new Map([
      [FIRST.key, '2.1'],
      [SECOND.key, '2.2'],
    ]),
    figures: new Map([
      [FIRST.key, FIRST],
      [SECOND.key, SECOND],
    ]),
    sources: new Map([[SOURCE.id, SOURCE]]),
    nodeId: 'n1',
    placedIn: new Map([
      [FIRST.key, 'n1'],
      [SECOND.key, 'n1'],
    ]),
    loading: false,
    ...overrides,
  };
}

function renderWith(markdown: string, value: FigureEnvironment | null = environment()) {
  return render(
    <FiguresContext.Provider value={value}>
      <MarkdownView markdown={markdown} sourceMap />
    </FiguresContext.Provider>,
  );
}

describe('figures in MarkdownView', () => {
  it('draws a placement as a numbered, captioned and credited figure', () => {
    const { container } = renderWith(`Text.\n\n![Zrádný poručík](fig:${FIRST.key})\n\nMore.`);

    const figure = container.querySelector('figure')!;
    expect(figure).toHaveAttribute('id', `figure-${FIRST.key}`);
    // Tagged with its source offsets, like other opaque output.
    expect(figure).toHaveAttribute('data-src-opaque', 'true');
    const caption = within(figure)
      .getByText(/Zrádný poručík/)
      .closest('figcaption')!;
    expect(caption).toHaveTextContent('Obrázek 2.1: Zrádný poručík. Zdroj:');
    // The credit is the engine's credit key, the source at the figure's page (the citation seam).
    expect(
      within(caption).getByTestId(`citation-chip-kb_${SOURCE.kbSourceId}_page_${FIRST.number}`),
    ).toHaveTextContent(SOURCE.name);
    const img = within(figure).getByRole('img', { name: 'Zrádný poručík' });
    expect(img.getAttribute('src')).toContain(
      `/api/v1/projects/p1/figures/${FIRST.key}/image?size=thumb`,
    );
  });

  it('prints a rebuilt table as a table under its own label, its reference too', () => {
    const table = {
      ...FIRST,
      kind: 'table',
      table: [
        ['Disciplína', 'Pohled'],
        ['Ekonomie', 'Sektor'],
      ],
    };
    const { container } = renderWith(
      `Viz [fig:${FIRST.key}].\n\n![Pohledy na službu](fig:${FIRST.key})`,
      environment({ figures: new Map([[FIRST.key, table]]) }),
    );
    const figure = container.querySelector('figure')!;
    expect(figure.querySelector('figcaption')).toHaveTextContent('Tabulka 2.1: Pohledy na službu.');
    expect(within(figure).getByRole('table', { name: /Tabulka 2\.1/ })).toBeInTheDocument();
    expect(within(figure).getByRole('columnheader', { name: 'Disciplína' })).toBeInTheDocument();
    expect(within(figure).getByRole('cell', { name: 'Sektor' })).toBeInTheDocument();
    expect(within(figure).queryByRole('img', { name: 'Pohledy na službu' })).toBeNull();
    expect(screen.getByRole('link', { name: 'tab.\u00a02.1' })).toBeInTheDocument();
  });

  it('prints a bare reference in parentheses, a repeat and a lone one not at all, as the book does', () => {
    const { container } = renderWith(
      `Economics sees productivity [fig:${FIRST.key}]. Science sees tools [fig:${FIRST.key}]. ` +
        `As shown in [fig:${SECOND.key}], it grows.\n\n![Zrádný poručík](fig:${FIRST.key})\n\n[fig:${FIRST.key}]`,
    );
    const prose = container.querySelector('p')!;
    expect(prose).toHaveTextContent(
      'Economics sees productivity (obr. 2.1). Science sees tools. As shown in obr. 2.2, it grows.',
    );
    expect(container.querySelector('p[hidden]')).not.toBeNull();
  });

  it('joins a citation and the reference after it into one parenthesis when the style prints one (#337)', () => {
    const key = 'kb_src_pdf_00000000_page_1_1';
    const markdown =
      `Economics sees productivity [${key}] [fig:${FIRST.key}]. ` +
      `Science sees tools [${key}] (viz [fig:${SECOND.key}]).`;
    const withStyle = (text: string) =>
      render(
        <CitationRenderingContext.Provider
          value={{ ...NO_RENDERING, clusters: { [key]: { text, markdown: text } } }}
        >
          <FiguresContext.Provider value={environment()}>
            <MarkdownView markdown={markdown} sourceMap />
          </FiguresContext.Provider>
        </CitationRenderingContext.Provider>,
      );
    const numeric = withStyle('(9, s. 1)');
    expect(numeric.container.querySelector('p')!).toHaveTextContent(
      'Economics sees productivity (9, s. 1; obr. 2.1). Science sees tools (9, s. 1; viz obr. 2.2).',
    );
    numeric.unmount();
    // Square brackets: no doubled bracket, and inside them the reference would read as a page of the source.
    const brackets = withStyle('[9, s. 1]');
    expect(brackets.container.querySelector('p')!).toHaveTextContent(
      'Economics sees productivity [9, s. 1] (obr. 2.1). Science sees tools [9, s. 1] (viz obr. 2.2).',
    );
  });

  it("falls back to the figure's own caption, and credits nothing for own work", () => {
    const own = { ...SOURCE, ownWork: true };
    const { container } = renderWith(
      `![](fig:${SECOND.key})`,
      environment({ sources: new Map([[own.id, own]]) }),
    );
    const caption = container.querySelector('figcaption')!;
    expect(caption).toHaveTextContent(`Obrázek 2.2: ${SECOND.caption}.`);
    expect(caption).not.toHaveTextContent('Zdroj');
  });

  it('opens the full picture from the thumbnail', async () => {
    const user = userEvent.setup();
    renderWith(`![Cap](fig:${FIRST.key})`);
    await user.click(screen.getByRole('button', { name: 'Enlarge Obrázek 2.1' }));
    const dialog = await screen.findByRole('dialog', { name: 'Obrázek 2.1' });
    expect(within(dialog).getByRole('img').getAttribute('src')).toContain('size=full');
  });

  it('renders references as the short label, capitalised at a sentence start', () => {
    renderWith(`[fig:${FIRST.key}] shows it, as does [fig:${SECOND.key}].`);
    const first = screen.getByRole('link', { name: 'Obr.\u00a02.1' });
    expect(first).toHaveAttribute('href', `#figure-${FIRST.key}`);
    expect(screen.getByRole('link', { name: 'obr.\u00a02.2' })).toBeInTheDocument();
  });

  // Issue #476: a tap on a touch screen focuses the link (Chrome); the picture is for a hovering
  // pointer or the keyboard's focus, not for that.
  it("shows a reference's picture on the keyboard's focus, not on a tap's", async () => {
    renderWith(`[fig:${FIRST.key}] shows it.`);
    const link = screen.getByRole('link', { name: 'Obr.\u00a02.1' });
    const picture = () => document.querySelector('[data-slot="hover-card-content"]');

    fireEvent.pointerDown(link, { pointerType: 'touch' });
    act(() => link.focus());
    await act(() => new Promise((resolve) => setTimeout(resolve, 400)));
    expect(picture()).toBeNull();
    act(() => link.blur());

    fireEvent.keyDown(document.body, { key: 'Tab' });
    act(() => link.focus());
    await waitFor(() => expect(picture()).not.toBeNull());
  });

  // Issue #485: one surface over the text. The picture gives way to the selection toolbar (or a
  // pinned citation card, a form) and does not come back when that goes.
  it('gives way to the selection toolbar, and does not come back with nothing at the reference', async () => {
    renderWith(`[fig:${FIRST.key}] shows it.`);
    const link = screen.getByRole('link', { name: 'Obr.\u00a02.1' });
    const picture = () => document.querySelector('[data-slot="hover-card-content"]');
    fireEvent.keyDown(document.body, { key: 'Tab' });
    act(() => link.focus());
    await waitFor(() => expect(picture()).not.toBeNull());
    act(() => useTextSurfaceStore.setState({ toolbar: true }));
    await waitFor(() => expect(picture()).toBeNull());
    act(() => link.blur());
    act(() => useTextSurfaceStore.setState({ toolbar: false }));
    await act(() => new Promise((resolve) => setTimeout(resolve, 400)));
    expect(picture()).toBeNull();
    // Nor does one asked for while it was blocked.
    act(() => useTextSurfaceStore.setState({ pinned: true }));
    fireEvent.keyDown(document.body, { key: 'Tab' });
    act(() => link.focus());
    await act(() => new Promise((resolve) => setTimeout(resolve, 400)));
    expect(picture()).toBeNull();
    act(() => useTextSurfaceStore.setState({ pinned: false }));
    await act(() => new Promise((resolve) => setTimeout(resolve, 400)));
    expect(picture()).toBeNull();
  });

  it('prints the caption as the engine does', () => {
    const { container } = renderWith(`![**Zrádný poručík** [kb_x_page_3_1]](fig:${FIRST.key})`);
    expect(container.querySelector('figcaption')).toHaveTextContent(
      'Obrázek 2.1: Zrádný poručík. Zdroj:',
    );
  });

  it('drops a repeated placement: printed once, at the first', () => {
    const { container } = renderWith(
      `![One](fig:${FIRST.key})\n\nText.\n\n![Again](fig:${FIRST.key})`,
    );
    const figures = container.querySelectorAll('figure');
    expect(figures).toHaveLength(2);
    expect(figures[0]).toHaveAttribute('id', `figure-${FIRST.key}`);
    expect(figures[0]).toHaveTextContent('Obrázek 2.1: One.');
    expect(figures[1]).not.toHaveAttribute('id');
    expect(figures[1]).toHaveAccessibleName('Placed again, printed as Obrázek 2.1');
    expect(figures[1]).not.toHaveTextContent('2.1');
  });

  it('drops a placement of a figure printed in another section', () => {
    const { container } = renderWith(
      `![Here](fig:${FIRST.key})`,
      environment({ placedIn: new Map([[FIRST.key, 'other']]) }),
    );
    expect(container.querySelector('figure')).toHaveAccessibleName(
      'Placed again, printed as Obrázek 2.1',
    );
  });

  it('draws a placement that is not a paragraph of its own as an inline picture, unnumbered', () => {
    const { container } = renderWith(
      `Text\n![Cap](fig:${FIRST.key})\n\n- ![Listed](fig:${SECOND.key})`,
    );
    expect(container.querySelector('figure')).toBeNull();
    expect(screen.getByRole('img', { name: 'Cap' })).toBeInTheDocument();
    expect(screen.getByRole('img', { name: 'Listed' })).toBeInTheDocument();
    expect(container).not.toHaveTextContent('Obrázek');
  });

  it('marks unknown figures and references to them as missing', () => {
    renderWith('![Lost](fig:fig_gone_page_1_1)\n\nSee [fig:fig_gone_page_1_1].');
    expect(screen.getByRole('img', { name: 'Missing figure: Lost' })).toBeInTheDocument();
    expect(
      screen.getByRole('img', { name: 'Reference to a missing figure: fig_gone_page_1_1' }),
    ).toBeInTheDocument();
  });

  it('draws every figure as missing without a figure environment', () => {
    renderWith(`![Cap](fig:${FIRST.key})`, null);
    expect(screen.getByRole('img', { name: 'Missing figure: Cap' })).toBeInTheDocument();
  });

  it('keeps a fig: image inside a line of text as a small picture', () => {
    const { container } = renderWith(`Inline ![Cap](fig:${FIRST.key}) picture.`);
    expect(container.querySelector('figure')).toBeNull();
    expect(screen.getByRole('img', { name: 'Cap' }).getAttribute('src')).toContain('size=thumb');
  });

  it('leaves code alone', () => {
    const { container } = renderWith('`[fig:x]` and\n\n```\n![a](fig:x)\n```');
    expect(container.querySelector('figure')).toBeNull();
    expect(container).toHaveTextContent('[fig:x]');
    expect(container).toHaveTextContent('![a](fig:x)');
  });
});
