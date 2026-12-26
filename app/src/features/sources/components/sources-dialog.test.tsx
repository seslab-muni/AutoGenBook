import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { SOURCE_JOBS_POLL_MS } from '@/api/queries/sources';
import { db } from '@/mocks/db';
import { server } from '@/mocks/server';
import { useUiStore } from '@/stores/ui-store';
import { renderWithProviders } from '@/test/component-test-utils';
import { FakeXhr } from '@/test/fake-xhr';

import { SourcesDialog } from './sources-dialog';

const PROJECT_ID = 'book-consensus-quantum-2026';

afterEach(() => {
  useUiStore.setState({ activeModal: null });
});

function openDialog(createXhr?: () => XMLHttpRequest) {
  useUiStore.setState({ activeModal: 'sources' });
  return renderWithProviders(
    <SourcesDialog projectId={PROJECT_ID} {...(createXhr ? { createXhr } : {})} />,
  );
}

/** The `<tr>` holding a source, found by its (unique) file name. */
function rowOf(name: string): HTMLElement {
  const [row] = screen
    .getAllByText(name)
    .map((element) => element.closest('tr'))
    .filter((element) => element !== null);
  expect(row).toBeDefined();
  return row!;
}

describe('SourcesDialog', () => {
  it("lists the project's sources with type, status, and citation count", async () => {
    openDialog();

    await screen.findByText('Lamport_1982_ByzantineGenerals.pdf');
    const row = rowOf('Lamport_1982_ByzantineGenerals.pdf');
    expect(within(row).getByText('PDF')).toBeInTheDocument();
    expect(within(row).getByRole('img', { name: 'Indexed · 48 chunks' })).toBeInTheDocument();
    expect(within(row).getByRole('img', { name: 'Record verified' })).toBeInTheDocument();
    expect(within(row).getByText('Lamport et al. (1982)')).toBeInTheDocument();
    // One `ragCitations` entry points at this source in the fixture outline.
    expect(within(row).getByText('1')).toBeInTheDocument();
  });

  it('lists every source of a project with more than one page of them', async () => {
    const template = [...db.sources.values()].find((source) => source.projectId === PROJECT_ID)!;
    const before = db.sourcesForProject(PROJECT_ID).length;
    for (let index = 0; index < 260; index += 1) {
      const id = `src-many-${index}`;
      db.sources.set(id, { ...template, id, name: `Many_${index}.pdf` });
    }
    openDialog();

    // The API pages at 50 (the first page) and 200: the last of them sits on the third page.
    expect(await screen.findByText('Many_259.pdf')).toBeInTheDocument();
    expect(screen.getByText(`Showing ${before + 260} of ${before + 260}`)).toBeInTheDocument();
  });

  it('filters by search text', async () => {
    const user = userEvent.setup();
    openDialog();

    await screen.findByText('Lamport_1982_ByzantineGenerals.pdf');
    await user.type(screen.getByLabelText('Search sources'), 'castro');

    expect(screen.getByText('Castro_Liskov_PBFT_TOCS.pdf')).toBeInTheDocument();
    expect(screen.queryByText('Lamport_1982_ByzantineGenerals.pdf')).not.toBeInTheDocument();
  });

  it('filters by type from the rail, showing a per-type count', async () => {
    const user = userEvent.setup();
    openDialog();

    await screen.findByText('Lamport_1982_ByzantineGenerals.pdf');
    const slidesFilter = screen.getByRole('button', { name: /^Slides/ });
    expect(slidesFilter).toHaveTextContent('1');
    await user.click(slidesFilter);

    expect(slidesFilter).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByText('MIT_6.824_Distributed_Systems_Slides.pptx')).toBeInTheDocument();
    expect(screen.queryByText('Lamport_1982_ByzantineGenerals.pdf')).not.toBeInTheDocument();
  });

  it('sorts by name when the Source column header is clicked', async () => {
    const user = userEvent.setup();
    openDialog();

    await screen.findByText('Lamport_1982_ByzantineGenerals.pdf');
    await user.click(screen.getByRole('button', { name: 'Source' }));

    expect(screen.getByRole('columnheader', { name: 'Source' })).toHaveAttribute(
      'aria-sort',
      'ascending',
    );
    const [firstRow] = within(screen.getByRole('table')).getAllByRole('row').slice(1);
    expect(firstRow).toHaveTextContent('BFT_Surface_Code_Syndrome_Specs.md');
  });

  it('shows only the sources whose record needs attention', async () => {
    const user = userEvent.setup();
    openDialog();

    await screen.findByText('Lamport_1982_ByzantineGenerals.pdf');
    const filter = screen.getByRole('button', { name: /^Needs attention/ });
    // Castro (suggested) and the three sources without a record.
    expect(filter).toHaveTextContent('4');
    await user.click(filter);

    expect(screen.getByText('Castro_Liskov_PBFT_TOCS.pdf')).toBeInTheDocument();
    expect(screen.getByText('Quantum_Syndrome_Defects_RawLog.txt')).toBeInTheDocument();
    expect(screen.queryByText('Lamport_1982_ByzantineGenerals.pdf')).not.toBeInTheDocument();
    expect(screen.queryByText('MIT_6.824_Distributed_Systems_Slides.pptx')).not.toBeInTheDocument();
  });

  it('fills a missing record from a pasted DOI and, saved unchanged, keeps it verified', async () => {
    const user = userEvent.setup();
    openDialog();

    await screen.findByText('Quantum_Syndrome_Defects_RawLog.txt');
    const row = rowOf('Quantum_Syndrome_Defects_RawLog.txt');
    await user.click(within(row).getByRole('button', { name: 'No record' }));

    const dialog = await screen.findByRole('dialog', { name: /Quantum_Syndrome_Defects_RawLog/ });
    const save = within(dialog).getByRole('button', { name: 'Save' });
    expect(save).toBeDisabled();
    await user.type(
      within(dialog).getByRole('textbox', { name: 'DOI, ISBN, arXiv ID or BibTeX' }),
      'https://doi.org/10.1145/357172.357176{Enter}',
    );

    await waitFor(() =>
      expect(within(dialog).getByLabelText('Title')).toHaveValue('The Byzantine Generals Problem'),
    );
    expect(within(dialog).getByLabelText('Author 1 family name')).toHaveValue('Lamport');
    expect(within(dialog).getByLabelText('Year')).toHaveValue('1982');
    await user.click(save);

    await waitFor(() =>
      expect(screen.queryByRole('dialog', { name: /Quantum_Syndrome/ })).toBeNull(),
    );
    expect(db.sources.get('file-quantum-syndrome-log-source')).toMatchObject({
      bibStatus: 'verified',
      bibSource: 'doi',
      bibRecord: { title: 'The Byzantine Generals Problem', DOI: '10.1145/357172.357176' },
    });
    await waitFor(() =>
      expect(
        within(rowOf('Quantum_Syndrome_Defects_RawLog.txt')).getByRole('img', {
          name: 'Record verified',
        }),
      ).toBeInTheDocument(),
    );
  });

  it('fills the form from a BibTeX entry and says inline when a DOI is unknown', async () => {
    const user = userEvent.setup();
    openDialog();

    await screen.findByText('BFT_Surface_Code_Syndrome_Specs.md');
    await user.click(
      within(rowOf('BFT_Surface_Code_Syndrome_Specs.md')).getByRole('button', {
        name: /No record/,
      }),
    );
    const dialog = await screen.findByRole('dialog');
    const quickFill = within(dialog).getByRole('textbox', {
      name: 'DOI, ISBN, arXiv ID or BibTeX',
    });

    await user.type(quickFill, '10.9999/unknown{Enter}');
    expect(await within(dialog).findByRole('alert')).toHaveTextContent(
      'No record found for this DOI',
    );

    await user.clear(quickFill);
    await user.click(quickFill);
    await user.paste(
      '@book{rostova,\n  title = {Surface Codes},\n  author = {Rostova, Elena},\n  year = {2026}\n}',
    );
    await user.click(within(dialog).getByRole('button', { name: 'Fill from BibTeX' }));

    await waitFor(() =>
      expect(within(dialog).getByLabelText('Title')).toHaveValue('Surface Codes'),
    );
    expect(within(dialog).getByLabelText('Author 1 given names')).toHaveValue('Elena');
    expect(within(dialog).queryByRole('alert')).toBeNull();
  });

  it("makes a looked-up record the user's once a field is edited", async () => {
    const user = userEvent.setup();
    openDialog();
    await screen.findByText('BFT_Surface_Code_Syndrome_Specs.md');
    const source = [...db.sources.values()].find(
      (s) => s.name === 'BFT_Surface_Code_Syndrome_Specs.md',
    )!;
    await user.click(
      within(rowOf('BFT_Surface_Code_Syndrome_Specs.md')).getByRole('button', { name: /record/i }),
    );
    const dialog = await screen.findByRole('dialog', { name: /BFT_Surface/ });
    await user.type(
      within(dialog).getByRole('textbox', { name: 'DOI, ISBN, arXiv ID or BibTeX' }),
      '10.1145/357172.357176{Enter}',
    );
    await waitFor(() =>
      expect(within(dialog).getByLabelText('Title')).toHaveValue('The Byzantine Generals Problem'),
    );
    await user.type(within(dialog).getByLabelText('Title'), ' (revised)');
    await user.click(within(dialog).getByRole('button', { name: 'Save' }));
    await waitFor(() =>
      expect(db.sources.get(source.id)).toMatchObject({ bibStatus: 'manual', bibSource: 'user' }),
    );
  });

  it('confirms a suggested record as it is', async () => {
    const user = userEvent.setup();
    openDialog();

    await screen.findByText('Castro_Liskov_PBFT_TOCS.pdf');
    await user.click(
      within(rowOf('Castro_Liskov_PBFT_TOCS.pdf')).getByRole('button', {
        name: /Record to confirm/,
      }),
    );
    const dialog = await screen.findByRole('dialog', { name: /Castro_Liskov/ });
    expect(within(dialog).getByLabelText('Title')).toHaveValue(
      'Practical Byzantine Fault Tolerance and Proactive Recovery',
    );
    await user.click(within(dialog).getByRole('button', { name: 'Confirm' }));

    await waitFor(() =>
      expect(db.sources.get('file-castro-liskov-pbft-source')?.bibStatus).toBe('manual'),
    );
    await waitFor(() =>
      expect(
        within(rowOf('Castro_Liskov_PBFT_TOCS.pdf')).getByRole('img', { name: 'Record confirmed' }),
      ).toBeInTheDocument(),
    );
  });

  it('says inline when the suggestion changed before it was confirmed, and shows the new one', async () => {
    const user = userEvent.setup();
    openDialog();

    await screen.findByText('Castro_Liskov_PBFT_TOCS.pdf');
    await user.click(
      within(rowOf('Castro_Liskov_PBFT_TOCS.pdf')).getByRole('button', {
        name: /Record to confirm/,
      }),
    );
    const dialog = await screen.findByRole('dialog', { name: /Castro_Liskov/ });

    // A lookup replaces the suggestion while the dialog is open.
    const id = 'file-castro-liskov-pbft-source';
    const source = db.sources.get(id)!;
    db.sources.set(id, {
      ...source,
      bibResolvedAt: '2026-12-19T10:00:00Z',
      bibRecord: { ...source.bibRecord!, title: 'Practical Byzantine Fault Tolerance' },
    });
    await user.click(within(dialog).getByRole('button', { name: 'Confirm' }));

    expect(await within(dialog).findByRole('alert')).toHaveTextContent(
      'The suggestion changed meanwhile',
    );
    expect(db.sources.get(id)?.bibStatus).toBe('suggested');
    await waitFor(() =>
      expect(within(dialog).getByLabelText('Title')).toHaveValue(
        'Practical Byzantine Fault Tolerance',
      ),
    );

    await user.click(within(dialog).getByRole('button', { name: 'Confirm' }));
    await waitFor(() => expect(db.sources.get(id)?.bibStatus).toBe('manual'));
  });

  it('says inline when lookups are rate-limited', async () => {
    server.use(
      http.post('*/api/v1/projects/:projectId/sources/:sourceId/bibliography/lookup', () =>
        HttpResponse.json(
          {
            type: 'about:blank',
            title: 'Too Many Requests',
            status: 429,
            code: 'too_many_lookups',
          },
          { status: 429, headers: { 'Content-Type': 'application/problem+json' } },
        ),
      ),
    );
    const user = userEvent.setup();
    openDialog();

    await screen.findByText('Quantum_Syndrome_Defects_RawLog.txt');
    await user.click(
      within(rowOf('Quantum_Syndrome_Defects_RawLog.txt')).getByRole('button', {
        name: 'No record',
      }),
    );
    const dialog = await screen.findByRole('dialog');
    await user.type(
      within(dialog).getByRole('textbox', { name: 'DOI, ISBN, arXiv ID or BibTeX' }),
      '10.1145/357172.357176{Enter}',
    );
    expect(await within(dialog).findByRole('alert')).toHaveTextContent('Too many lookups');
  });

  it('saves an edited suggestion instead of confirming it, and requires a title', async () => {
    const user = userEvent.setup();
    openDialog();

    await screen.findByText('Castro_Liskov_PBFT_TOCS.pdf');
    await user.click(
      within(rowOf('Castro_Liskov_PBFT_TOCS.pdf')).getByRole('button', {
        name: /Record to confirm/,
      }),
    );
    const dialog = await screen.findByRole('dialog', { name: /Castro_Liskov/ });
    await user.clear(within(dialog).getByLabelText('Title'));
    await user.click(within(dialog).getByRole('button', { name: 'Save' }));
    const title = within(dialog).getByLabelText('Title');
    expect(title).toHaveAttribute('aria-invalid', 'true');
    expect(title).toHaveFocus();
    expect(title).toHaveAccessibleDescription('Required');
    expect(db.sources.get('file-castro-liskov-pbft-source')?.bibStatus).toBe('suggested');

    await user.type(within(dialog).getByLabelText('Title'), 'PBFT');
    await user.click(within(dialog).getByRole('button', { name: 'Remove author 2' }));
    await user.click(within(dialog).getByRole('button', { name: 'Save' }));

    await waitFor(() =>
      expect(db.sources.get('file-castro-liskov-pbft-source')).toMatchObject({
        bibStatus: 'manual',
        bibRecord: { title: 'PBFT', author: [{ family: 'Castro', given: 'Miguel' }] },
      }),
    );
  });

  it('flips an author between person and organisation under one name, keeping the text', async () => {
    const user = userEvent.setup();
    openDialog();

    await screen.findByText('Castro_Liskov_PBFT_TOCS.pdf');
    await user.click(
      within(rowOf('Castro_Liskov_PBFT_TOCS.pdf')).getByRole('button', {
        name: /Record to confirm/,
      }),
    );
    const dialog = await screen.findByRole('dialog', { name: /Castro_Liskov/ });
    const toggle = within(dialog).getByRole('button', { name: 'Author 1: organisation' });
    expect(toggle).toHaveAttribute('aria-pressed', 'false');
    await user.click(toggle);
    expect(toggle).toHaveAttribute('aria-pressed', 'true');
    expect(within(dialog).getByLabelText('Author 1 organisation')).toHaveValue('Miguel Castro');
    await user.click(toggle);
    expect(within(dialog).getByLabelText('Author 1 family name')).toHaveValue('Castro');
    expect(within(dialog).getByLabelText('Author 1 given names')).toHaveValue('Miguel');
  });

  it('marks the field a 422 names and moves focus to it', async () => {
    server.use(
      http.patch('*/api/v1/projects/:projectId/sources/:sourceId', () =>
        HttpResponse.json(
          {
            type: 'about:blank',
            title: 'Validation Failed',
            status: 422,
            instance:
              '/api/v1/projects/book-consensus-quantum-2026/sources/file-castro-liskov-pbft-source',
            detail: [
              {
                type: 'value_error',
                loc: ['body', 'bibRecord'],
                msg: 'Value error, `container-title` is longer than 2000 characters',
              },
            ],
          },
          { status: 422, headers: { 'Content-Type': 'application/problem+json' } },
        ),
      ),
    );
    const user = userEvent.setup();
    openDialog();

    await screen.findByText('Castro_Liskov_PBFT_TOCS.pdf');
    await user.click(
      within(rowOf('Castro_Liskov_PBFT_TOCS.pdf')).getByRole('button', {
        name: /Record to confirm/,
      }),
    );
    const dialog = await screen.findByRole('dialog', { name: /Castro_Liskov/ });
    await user.type(within(dialog).getByLabelText('Title'), '!');
    await user.click(within(dialog).getByRole('button', { name: 'Save' }));

    const journal = within(dialog).getByLabelText('Journal');
    await waitFor(() => expect(journal).toHaveFocus());
    expect(journal).toHaveAttribute('aria-invalid', 'true');
    expect(journal).toHaveAccessibleDescription('At most 2000 characters');
  });

  it('sends one lookup however often Enter is pressed while it runs', async () => {
    let lookups = 0;
    server.use(
      http.post('*/api/v1/projects/:projectId/sources/:sourceId/bibliography/lookup', async () => {
        lookups += 1;
        await new Promise((resolve) => setTimeout(resolve, 200));
        return HttpResponse.json(
          { type: 'about:blank', title: 'Not Found', status: 404 },
          { status: 404, headers: { 'Content-Type': 'application/problem+json' } },
        );
      }),
    );
    const user = userEvent.setup();
    openDialog();

    await screen.findByText('Quantum_Syndrome_Defects_RawLog.txt');
    await user.click(
      within(rowOf('Quantum_Syndrome_Defects_RawLog.txt')).getByRole('button', {
        name: 'No record',
      }),
    );
    const dialog = await screen.findByRole('dialog');
    await user.type(
      within(dialog).getByRole('textbox', { name: 'DOI, ISBN, arXiv ID or BibTeX' }),
      '10.1145/357172.357176{Enter}{Enter}{Enter}',
    );
    expect(await within(dialog).findByRole('alert')).toHaveTextContent('No record found');
    expect(lookups).toBe(1);
  });

  it('looks a record up again', async () => {
    const user = userEvent.setup();
    openDialog();

    await screen.findByText('Castro_Liskov_PBFT_TOCS.pdf');
    await user.click(
      within(rowOf('Castro_Liskov_PBFT_TOCS.pdf')).getByRole('button', {
        name: /Record to confirm/,
      }),
    );
    const dialog = await screen.findByRole('dialog', { name: /Castro_Liskov/ });
    await user.click(within(dialog).getByRole('button', { name: 'Look up again' }));

    await waitFor(() =>
      expect(db.sources.get('file-castro-liskov-pbft-source')?.jobs).toEqual([
        expect.objectContaining({ kind: 'bibliography', status: expect.any(String) }),
      ]),
    );
    expect(
      await within(dialog).findByRole('img', { name: 'Looking up the record' }),
    ).toBeInTheDocument();
    expect(within(dialog).getByRole('button', { name: 'Look up again' })).toBeDisabled();
  });

  it('detaches a source after confirmation', async () => {
    const user = userEvent.setup();
    openDialog();

    await screen.findByText('Lamport_1982_ByzantineGenerals.pdf');
    await user.click(
      screen.getByRole('button', { name: /Lamport_1982_ByzantineGenerals.pdf actions/i }),
    );
    await user.click(await screen.findByRole('menuitem', { name: /detach/i }));
    await user.click(await screen.findByRole('button', { name: /^detach$/i }));

    await waitFor(() =>
      expect(screen.queryByText('Lamport_1982_ByzantineGenerals.pdf')).not.toBeInTheDocument(),
    );
  });

  it('detaches several selected sources at once', async () => {
    const user = userEvent.setup();
    openDialog();

    await screen.findByText('Lamport_1982_ByzantineGenerals.pdf');
    await user.click(screen.getByLabelText('Select Lamport_1982_ByzantineGenerals.pdf'));
    await user.click(screen.getByLabelText('Select Castro_Liskov_PBFT_TOCS.pdf'));
    expect(screen.getByText('2 selected')).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: /^detach$/i }));
    const confirm = await screen.findByRole('alertdialog', { name: /detach 2 sources/i });
    await user.click(within(confirm).getByRole('button', { name: /^detach$/i }));

    await waitFor(() => {
      expect(screen.queryByText('Lamport_1982_ByzantineGenerals.pdf')).not.toBeInTheDocument();
      expect(screen.queryByText('Castro_Liskov_PBFT_TOCS.pdf')).not.toBeInTheDocument();
    });
    expect(screen.queryByText(/selected$/)).not.toBeInTheDocument();
  });

  it('attaches a newly uploaded eligible file as a source', async () => {
    const user = userEvent.setup();
    let fake!: FakeXhr;
    openDialog(() => (fake = new FakeXhr()) as unknown as XMLHttpRequest);

    await screen.findByText('Lamport_1982_ByzantineGenerals.pdf');
    await user.upload(
      screen.getByLabelText('Upload files'),
      new File(['# notes'], 'ExtraNotes.md', { type: 'text/markdown' }),
    );
    fake.respond(201, { id: 'new-file-1', filename: 'ExtraNotes.md', kbEligible: true });

    expect(await screen.findByText('ExtraNotes.md')).toBeInTheDocument();
  });

  it('polls while a record lookup runs and stops once none is active', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      // The uploaded file, as the real upload would have stored it.
      db.files.set('new-file-1', {
        id: 'new-file-1',
        filename: 'ExtraNotes.md',
        contentType: 'text/markdown',
        sizeBytes: 7,
        sha256: '0'.repeat(64),
        kind: 'upload',
        kbEligible: true,
        createdAt: '2026-12-19T00:00:00Z',
      });
      let listReads = 0;
      server.events.on('request:start', ({ request }) => {
        if (request.method === 'GET' && new URL(request.url).pathname.endsWith('/sources')) {
          listReads += 1;
        }
      });
      const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
      let fake!: FakeXhr;
      openDialog(() => (fake = new FakeXhr()) as unknown as XMLHttpRequest);

      await screen.findByText('Lamport_1982_ByzantineGenerals.pdf');
      await user.upload(
        screen.getByLabelText('Upload files'),
        new File(['# notes'], 'ExtraNotes.md', { type: 'text/markdown' }),
      );
      fake.respond(201, { id: 'new-file-1', filename: 'ExtraNotes.md', kbEligible: true });
      // The attach's list refresh is debounced (`useAddSourceMutation`).
      await vi.advanceTimersByTimeAsync(1_000);

      await waitFor(() =>
        expect(
          within(rowOf('ExtraNotes.md')).getByRole('img', { name: 'Looking up the record' }),
        ).toBeInTheDocument(),
      );

      // The mock worker finishes a job 4 s after it was queued.
      await vi.advanceTimersByTimeAsync(4 * SOURCE_JOBS_POLL_MS);
      await waitFor(() =>
        expect(
          within(rowOf('ExtraNotes.md')).getByRole('img', { name: 'No record' }),
        ).toBeInTheDocument(),
      );

      const readsWhenDone = listReads;
      await vi.advanceTimersByTimeAsync(SOURCE_JOBS_POLL_MS * 5);
      expect(listReads).toBe(readsWhenDone);
    } finally {
      server.events.removeAllListeners();
      vi.useRealTimers();
    }
  });

  it('shows which outline nodes select each source in the "Used in" column (issue #138)', async () => {
    const chapter = db.outlineNodes.get('ch-2')!;
    db.outlineNodes.set('ch-2', {
      ...chapter,
      sourceScope: 'selected',
      sourceIds: ['file-lamport-1982-source'],
    });
    openDialog();

    await screen.findByText('Lamport_1982_ByzantineGenerals.pdf');
    await waitFor(() =>
      expect(
        within(rowOf('Lamport_1982_ByzantineGenerals.pdf')).getByText('§2'),
      ).toBeInTheDocument(),
    );
    expect(within(rowOf('Castro_Liskov_PBFT_TOCS.pdf')).getByText('—')).toBeInTheDocument();
  });

  it("assigns selected sources to chapters, keeping a chapter's existing selection", async () => {
    const chapter = db.outlineNodes.get('ch-2')!;
    db.outlineNodes.set('ch-2', {
      ...chapter,
      sourceScope: 'selected',
      sourceIds: ['file-lamport-1982-source'],
    });
    const user = userEvent.setup();
    openDialog();

    await screen.findByText('Castro_Liskov_PBFT_TOCS.pdf');
    await user.click(screen.getByRole('checkbox', { name: 'Select Castro_Liskov_PBFT_TOCS.pdf' }));
    await user.click(screen.getByRole('button', { name: 'Assign to chapters…' }));

    const popover = await screen.findByRole('dialog', { name: 'Assign to chapters' });
    expect(within(popover).getByText('Add 1 source to…')).toBeInTheDocument();
    const assign = within(popover).getByRole('button', { name: 'Assign' });
    expect(assign).toBeDisabled();
    await user.click(within(popover).getByRole('checkbox', { name: /^§2 / }));
    await user.click(within(popover).getByRole('checkbox', { name: /^§3 / }));
    await user.click(assign);

    await waitFor(() =>
      expect(db.outlineNodes.get('ch-3')).toMatchObject({
        sourceScope: 'selected',
        sourceIds: ['file-castro-liskov-pbft-source'],
      }),
    );
    expect(db.outlineNodes.get('ch-2')?.sourceIds).toEqual([
      'file-lamport-1982-source',
      'file-castro-liskov-pbft-source',
    ]);
    await waitFor(() =>
      expect(screen.queryByRole('dialog', { name: 'Assign to chapters' })).not.toBeInTheDocument(),
    );
  });
});
