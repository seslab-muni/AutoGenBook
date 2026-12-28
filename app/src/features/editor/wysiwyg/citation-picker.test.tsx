import { act, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';

import { CitationPicker, type CitableSource } from './citation-picker';

const SOURCES: CitableSource[] = [
  {
    kbSourceId: 'maglio_pdf_1a2b3c4d',
    label: 'Maglio et al. (2009)',
    detail: 'The service system is the basic abstraction of service science',
    search: 'maglio vargo 2009 the service system is the basic abstraction maglio.pdf',
    slides: false,
    locatorCount: 10,
  },
  {
    kbSourceId: 'spohrer_pdf_5e6f7a8b',
    label: 'Spohrer et al. (2022)',
    detail: 'Service in the AI Era',
    search: 'spohrer 2022 service in the ai era spohrer.pdf',
    slides: false,
    locatorCount: null,
  },
  {
    kbSourceId: 'workshop_pptx_9c0d1e2f',
    label: 'Novák (2026)',
    detail: 'Workshop 3',
    search: 'novák 2026 workshop 3 workshop.pptx',
    slides: true,
    locatorCount: 6,
  },
  {
    kbSourceId: 'notes_md_3f4a5b6c',
    label: 'Lecture notes',
    detail: '',
    search: 'lecture notes notes.md',
    slides: false,
    locatorCount: 0,
  },
];

function open() {
  const resolve = vi.fn();
  render(<CitationPicker request={{ x: 10, y: 10, resolve }} sources={SOURCES} />);
  return { resolve, user: userEvent.setup() };
}

describe('CitationPicker', () => {
  it('searches by author, title or year and chooses with the keyboard', async () => {
    const { resolve, user } = open();
    expect(screen.getByRole('combobox', { name: 'Source' })).toHaveFocus();
    await user.keyboard('2022');
    expect(screen.getAllByRole('option')).toHaveLength(1);
    await user.keyboard('{Enter}');
    expect(resolve).toHaveBeenCalledWith('[kb_spohrer_pdf_5e6f7a8b]');
  });

  it('opened while the sources load, it shows that and fills when they come (issue #255)', async () => {
    const resolve = vi.fn();
    const request = { x: 10, y: 10, resolve };
    const { rerender } = render(<CitationPicker request={request} sources={[]} loading />);
    expect(screen.getByRole('status', { name: 'Loading sources' })).toBeInTheDocument();
    await userEvent.setup().keyboard('2022');
    rerender(<CitationPicker request={request} sources={SOURCES} loading={false} />);
    expect(screen.queryByRole('status', { name: 'Loading sources' })).not.toBeInTheDocument();
    expect(screen.getAllByRole('option')).toHaveLength(1);
  });

  it('arrows move the choice; a page goes into the marker', async () => {
    const { resolve, user } = open();
    await user.keyboard('{ArrowDown}');
    expect(screen.getAllByRole('option')[1]).toHaveAttribute('aria-selected', 'true');
    await user.type(screen.getByRole('textbox', { name: 'Page' }), '12a');
    await user.keyboard('{Enter}');
    expect(resolve).toHaveBeenCalledWith('[kb_spohrer_pdf_5e6f7a8b_page_12]');
  });

  it('refuses a page the file does not have until it is corrected (close-out item 5)', async () => {
    const { resolve, user } = open();
    const page = screen.getByRole('textbox', { name: 'Page' });
    await user.type(page, '11'); // Maglio has 10 pages
    expect(page).toHaveAttribute('aria-invalid', 'true');
    await user.keyboard('{Enter}');
    expect(resolve).not.toHaveBeenCalled();
    await user.clear(page);
    await user.type(page, '10');
    expect(page).not.toHaveAttribute('aria-invalid');
    await user.keyboard('{Enter}');
    expect(resolve).toHaveBeenCalledWith('[kb_maglio_pdf_1a2b3c4d_page_10]');
  });

  it('refuses page 0, shows the range, and takes no page for a file without pages', async () => {
    const { resolve, user } = open();
    const page = screen.getByRole('textbox', { name: 'Page' });
    expect(page).toHaveAttribute('placeholder', '1–10');
    expect(page).toHaveAccessibleDescription('p. 1–10');
    await user.type(page, '0');
    expect(page).toHaveAttribute('aria-invalid', 'true');
    await user.clear(page);
    await user.type(screen.getByRole('combobox', { name: 'Source' }), 'notes');
    expect(screen.getByRole('textbox', { name: 'Page' })).toBeDisabled();
    await user.keyboard('{Enter}');
    expect(resolve).toHaveBeenCalledWith('[kb_notes_md_3f4a5b6c]');
  });

  it('a slide deck takes a slide number', async () => {
    const { resolve, user } = open();
    await user.keyboard('workshop');
    await user.type(screen.getByRole('textbox', { name: 'Slide' }), '4');
    await user.keyboard('{Enter}');
    expect(resolve).toHaveBeenCalledWith('[kb_workshop_pptx_9c0d1e2f_slide_4]');
  });

  it('a press outside cancels', async () => {
    const { resolve, user } = open();
    await user.click(document.body);
    expect(resolve).toHaveBeenCalledWith(null);
  });

  // Issue #506: a Tab out lands where it goes (the caller gives focus back to the text only when
  // it went nowhere), and only once it has landed does the picker cancel.
  it('focus moving out cancels it, with focus already on the next control', async () => {
    const resolve = vi.fn(() => {
      seen.push(document.activeElement);
    });
    const seen: (Element | null)[] = [];
    render(
      <>
        <CitationPicker request={{ x: 10, y: 10, resolve }} sources={SOURCES} />
        <button type="button">Next</button>
      </>,
    );
    act(() => screen.getByRole('button', { name: 'Next' }).focus());
    expect(resolve).toHaveBeenCalledWith(null);
    expect(seen[0]).toBe(screen.getByRole('button', { name: 'Next' }));
  });

  it('Escape cancels; a click chooses', async () => {
    const { resolve, user } = open();
    await user.keyboard('{Escape}');
    expect(resolve).toHaveBeenCalledWith(null);
    resolve.mockClear();
    await user.click(screen.getByRole('option', { name: /Maglio/ }));
    expect(resolve).toHaveBeenCalledWith('[kb_maglio_pdf_1a2b3c4d]');
  });
});
