import userEvent from '@testing-library/user-event';
import { screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';

import type { LibraryPreview } from '@/api/types';
import { db } from '@/mocks/db';
import { useUiStore } from '@/stores/ui-store';
import { renderWithProviders } from '@/test/component-test-utils';

import { SourcesDialog } from './sources-dialog';

const PROJECT_ID = 'book-consensus-quantum-2026';

afterEach(() => {
  useUiStore.setState({ activeModal: null });
});

function sourceId(name: string): string {
  const source = [...db.sources.values()].find((s) => s.name === name);
  if (!source) throw new Error(`no source ${name}`);
  return source.id;
}

function preview(): LibraryPreview {
  const lamport = sourceId('Lamport_1982_ByzantineGenerals.pdf');
  const castro = sourceId('Castro_Liskov_PBFT_TOCS.pdf');
  return {
    format: 'bibtex',
    skipped: 1,
    unreadable: 0,
    entries: [
      {
        index: 0,
        record: {
          id: 'lamport',
          type: 'article-journal',
          title: 'The Byzantine Generals Problem',
          author: [{ family: 'Lamport', given: 'Leslie' }],
          issued: { 'date-parts': [[1982]] },
          DOI: '10.1145/357172.357176',
        },
        match: { sourceId: lamport, basis: 'doi', sure: true },
        source: {
          id: lamport,
          name: 'Lamport_1982_ByzantineGenerals.pdf',
          bibStatus: 'verified',
          bibRecord: { id: 'x', type: 'article-journal', title: 'Byzantine generals' },
        },
      },
      {
        index: 1,
        record: {
          id: 'castro',
          type: 'article-journal',
          title: 'Practical Byzantine Fault Tolerance',
          author: [{ family: 'Castro', given: 'Miguel' }],
        },
        match: { sourceId: castro, basis: 'title', sure: false },
        source: {
          id: castro,
          name: 'Castro_Liskov_PBFT_TOCS.pdf',
          bibStatus: 'missing',
          bibRecord: null,
        },
      },
      {
        index: 2,
        record: {
          id: 'rvvi',
          type: 'report',
          title: 'Metodika hodnocení výzkumných organizací',
          author: [{ literal: 'Rada pro výzkum, vývoj a inovace' }],
          issued: { 'date-parts': [[2017]] },
        },
      },
    ],
  } as LibraryPreview;
}

describe('ImportLibraryDialog (issue #375)', () => {
  it('reads a file, waits on doubt and on replacing a verified record, imports what is ticked', async () => {
    db.libraryPreview = preview();
    const user = userEvent.setup();
    useUiStore.setState({ activeModal: 'sources' });
    renderWithProviders(<SourcesDialog projectId={PROJECT_ID} />);

    await user.click(await screen.findByRole('button', { name: 'Import library' }));
    const dialog = await screen.findByRole('dialog', { name: 'Import library' });
    const file = new File(['@article{lamport, title={x}}'], 'moje.bib', { type: 'text/plain' });
    await user.upload(within(dialog).getByLabelText('Library file'), file);

    const lamport = await within(dialog).findByRole('checkbox', {
      name: 'Import The Byzantine Generals Problem',
    });
    // A sure match, but it would replace a verified record: not ticked.
    expect(lamport).not.toBeChecked();
    expect(
      within(dialog).getByRole('img', { name: 'Lamport_1982_ByzantineGenerals.pdf, by DOI' }),
    ).toBeInTheDocument();
    // Doubtful: the author confirms.
    expect(
      within(dialog).getByRole('checkbox', { name: 'Import Practical Byzantine Fault Tolerance' }),
    ).not.toBeChecked();
    expect(
      within(dialog).getByRole('img', { name: 'Maybe Castro_Liskov_PBFT_TOCS.pdf, by title' }),
    ).toBeInTheDocument();
    // No source: "no file yet", ticked.
    expect(
      within(dialog).getByRole('checkbox', {
        name: 'Import Metodika hodnocení výzkumných organizací',
      }),
    ).toBeChecked();
    expect(within(dialog).getByText(/3 entries · 1 without a title/)).toBeInTheDocument();

    await user.click(
      within(dialog).getByRole('checkbox', { name: 'Import Practical Byzantine Fault Tolerance' }),
    );
    await user.click(within(dialog).getByRole('button', { name: 'Import 2' }));
    await waitFor(() => expect(db.libraryImports).toHaveLength(1));
    expect(db.libraryImports[0]).toEqual([
      { index: 1, sourceId: sourceId('Castro_Liskov_PBFT_TOCS.pdf'), expectedStatus: 'missing' },
      { index: 2 },
    ]);
    await waitFor(() =>
      expect(screen.queryByRole('dialog', { name: 'Import library' })).not.toBeInTheDocument(),
    );

    // The entry with no file is listed under its own filter, with a way to attach one.
    await user.click(await screen.findByRole('button', { name: /No file yet/ }));
    const list = await screen.findByRole('list', { name: 'No file yet' });
    expect(within(list).getByText('Metodika hodnocení výzkumných organizací')).toBeInTheDocument();
    expect(within(list).getByText('Rada pro výzkum, vývoj a inovace · 2017')).toBeInTheDocument();
    expect(
      within(list).getByRole('button', {
        name: 'Attach a file to Metodika hodnocení výzkumných organizací',
      }),
    ).toBeInTheDocument();
    await user.click(
      within(list).getByRole('button', { name: 'Remove Metodika hodnocení výzkumných organizací' }),
    );
    await waitFor(() => expect(db.libraryEntries).toEqual([]));
  });

  it('says why a file could not be read', async () => {
    const user = userEvent.setup();
    useUiStore.setState({ activeModal: 'sources' });
    renderWithProviders(<SourcesDialog projectId={PROJECT_ID} />);
    await user.click(await screen.findByRole('button', { name: 'Import library' }));
    const dialog = await screen.findByRole('dialog', { name: 'Import library' });
    await user.upload(
      within(dialog).getByLabelText('Library file'),
      new File(['hello'], 'notes.txt'),
    );
    expect(await within(dialog).findByRole('alert')).toHaveTextContent(
      'not a BibTeX, CSL-JSON or RIS export',
    );
  });
});
