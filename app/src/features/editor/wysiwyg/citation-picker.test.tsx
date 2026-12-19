import { render, screen } from '@testing-library/react';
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
  },
  {
    kbSourceId: 'spohrer_pdf_5e6f7a8b',
    label: 'Spohrer et al. (2022)',
    detail: 'Service in the AI Era',
    search: 'spohrer 2022 service in the ai era spohrer.pdf',
    slides: false,
  },
  {
    kbSourceId: 'workshop_pptx_9c0d1e2f',
    label: 'Novák (2026)',
    detail: 'Workshop 3',
    search: 'novák 2026 workshop 3 workshop.pptx',
    slides: true,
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

  it('arrows move the choice; a page goes into the marker', async () => {
    const { resolve, user } = open();
    await user.keyboard('{ArrowDown}');
    expect(screen.getAllByRole('option')[1]).toHaveAttribute('aria-selected', 'true');
    await user.type(screen.getByRole('textbox', { name: 'Page' }), '12a');
    await user.keyboard('{Enter}');
    expect(resolve).toHaveBeenCalledWith('[kb_spohrer_pdf_5e6f7a8b_page_12]');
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

  it('Escape cancels; a click chooses', async () => {
    const { resolve, user } = open();
    await user.keyboard('{Escape}');
    expect(resolve).toHaveBeenCalledWith(null);
    resolve.mockClear();
    await user.click(screen.getByRole('option', { name: /Maglio/ }));
    expect(resolve).toHaveBeenCalledWith('[kb_maglio_pdf_1a2b3c4d]');
  });
});
