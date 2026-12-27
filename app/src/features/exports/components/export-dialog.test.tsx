import userEvent from '@testing-library/user-event';
import { screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { subscribeRunEvents } from '@/api/sse';
import { db } from '@/mocks/db';
import { server } from '@/mocks/server';
import { useUiStore } from '@/stores/ui-store';
import { renderRouterApp } from '@/test/router-test-utils';
import { DEFAULT_RUN_OPTIONS } from '@/test/run-options-fixture';

// Every route in this suite mounts `ExportDialog`, which (via `RunCostSummary`'s sibling
// `useRunStream` call) opens an SSE subscription for any in-flight export run — mocked per the
// project's convention (see `use-run-stream.test.ts`) rather than relying on real `EventSource`
// support in jsdom. The dialog's own "swap to a download link" behavior is driven by its direct
// polling of `GET /runs/{runId}` (see `export-dialog.tsx`'s `refetchInterval`), so it doesn't
// depend on the mocked stream ever firing.
vi.mock('@/api/sse', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/api/sse')>();
  return { ...actual, subscribeRunEvents: vi.fn() };
});
const mockedSubscribe = vi.mocked(subscribeRunEvents);

const PROJECT_ID = 'book-consensus-quantum-2026';
const RUN_ID = 'book-consensus-quantum-2026-run-1';

beforeEach(() => {
  mockedSubscribe.mockReset();
  mockedSubscribe.mockReturnValue(vi.fn());
});

afterEach(() => {
  useUiStore.setState({ activeModal: null });
});

async function openExportDialog() {
  const user = userEvent.setup();
  renderRouterApp(`/p/${PROJECT_ID}`);
  await screen.findByRole('heading', { name: /Distributed Consensus & Quantum Fault/i });
  await user.click(screen.getByRole('button', { name: /^export$/i }));
  await screen.findByRole('heading', { name: 'Export', level: 2 });
  // Loaded when it first opens: its runs arrive after the dialog does.
  await screen.findByTestId('export-card-markdown', {}, { timeout: 5000 });
  return user;
}

function cardFor(kind: 'markdown' | 'bib' | 'tex' | 'pdf' | 'docx'): HTMLElement {
  return screen.getByTestId(`export-card-${kind}`);
}

describe('ExportDialog', () => {
  it('offers immediate downloads for Markdown/BibTeX and "Build" actions for LaTeX/PDF', async () => {
    await openExportDialog();

    const markdownCard = cardFor('markdown');
    const markdownLink = await within(markdownCard).findByRole('link', { name: /download/i });
    expect(markdownLink).toHaveAttribute(
      'href',
      expect.stringContaining(`/api/v1/files/${RUN_ID}-artifact-md/content`),
    );

    const bibCard = cardFor('bib');
    expect(within(bibCard).getByRole('link', { name: /download/i })).toHaveAttribute(
      'href',
      expect.stringContaining(`/api/v1/files/${RUN_ID}-artifact-bib/content`),
    );

    expect(screen.getByRole('button', { name: 'Build LaTeX' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Build PDF' })).toBeInTheDocument();
  });

  it('downloads the Markdown as its bundle with figures when the run made one', async () => {
    const fileId = `${RUN_ID}-artifact-bundle`;
    db.runArtifacts.set(RUN_ID, [
      ...(db.runArtifacts.get(RUN_ID) ?? []),
      {
        kind: 'markdown_bundle',
        relativePath: 'book.zip',
        fileId,
        filename: 'book.zip',
        sizeBytes: 4096,
        contentType: 'application/zip',
      },
    ]);

    await openExportDialog();

    const link = within(cardFor('markdown')).getByRole('link', { name: /download/i });
    expect(link).toHaveAttribute(
      'href',
      expect.stringContaining(`/api/v1/files/${fileId}/content`),
    );
    expect(link).toHaveAttribute('download', 'book.zip');
  });

  it('shows a download link instead of a Build button when the base run already has a tex artifact', async () => {
    const artifacts = db.runArtifacts.get(RUN_ID) ?? [];
    const fileId = `${RUN_ID}-artifact-tex`;
    db.runArtifacts.set(RUN_ID, [
      ...artifacts,
      {
        kind: 'tex',
        relativePath: 'book.tex',
        fileId,
        filename: 'book.tex',
        sizeBytes: 65_536,
        contentType: 'text/x-tex',
      },
    ]);
    db.files.set(fileId, {
      id: fileId,
      filename: 'book.tex',
      contentType: 'text/x-tex',
      sizeBytes: 65_536,
      sha256: fileId,
      kind: 'artifact',
      kbEligible: false,
      createdAt: db.now(),
    });

    await openExportDialog();

    expect(screen.queryByRole('button', { name: 'Build LaTeX' })).not.toBeInTheDocument();
    const latexCard = cardFor('tex');
    expect(within(latexCard).getByRole('link', { name: /download/i })).toHaveAttribute(
      'href',
      expect.stringContaining(`/api/v1/files/${fileId}/content`),
    );
  });

  it('builds a PDF and swaps the card to a download link once the export run succeeds, with no reload', async () => {
    const user = await openExportDialog();

    await user.click(screen.getByRole('button', { name: 'Build PDF' }));
    expect(await screen.findByText(/building/i)).toBeInTheDocument();

    // `driveFakeRun`'s own timeline reaches `succeeded` in well under 1s (a 300ms start delay, a
    // 150ms `running` step, a 350ms `succeeded` step) plus a couple of the dialog's 400ms
    // `refetchInterval` polls on top, entirely on real timers - the very generous budget here is
    // headroom against a busy CI runner's real-timer jitter, not the nominal time this ever takes.
    // (The CI timeouts once blamed on jitter - issue #124, PR #125/#126 - were the poll race the
    // next test pins down.)
    await waitFor(
      () => {
        const pdfCard = cardFor('pdf');
        expect(within(pdfCard).getByRole('link', { name: /download/i })).toBeInTheDocument();
      },
      { timeout: 60000 },
    );
  }, 65000);

  it('builds a Word document and offers its download (issue #364)', async () => {
    const user = await openExportDialog();
    // The author is told before building, and still after, that Word's citations are not fields.
    const note = 'Citations and bibliography are static text.';
    expect(within(cardFor('docx')).getByText(note)).toBeInTheDocument();
    expect(within(cardFor('tex')).queryByText(note)).not.toBeInTheDocument();
    expect(within(cardFor('pdf')).queryByText(note)).not.toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Build Word' }));
    await waitFor(
      () => {
        const docxCard = cardFor('docx');
        expect(within(docxCard).getByRole('link', { name: /download/i })).toHaveAttribute(
          'download',
          'book.docx',
        );
      },
      { timeout: 60000 },
    );
    expect(within(cardFor('docx')).getByText(note)).toBeInTheDocument();
  }, 65000);

  it("rebuilds with the current text and then offers the rebuilt PDF instead of the base run's", async () => {
    const fileId = `${RUN_ID}-artifact-pdf`;
    db.runArtifacts.set(RUN_ID, [
      ...(db.runArtifacts.get(RUN_ID) ?? []),
      {
        kind: 'pdf',
        relativePath: 'book.pdf',
        fileId,
        filename: 'book.pdf',
        sizeBytes: 1024,
        contentType: 'application/pdf',
      },
    ]);
    db.files.set(fileId, {
      id: fileId,
      filename: 'book.pdf',
      contentType: 'application/pdf',
      sizeBytes: 1024,
      sha256: fileId,
      kind: 'artifact',
      kbEligible: false,
      createdAt: db.now(),
    });
    const user = await openExportDialog();
    const baseHref = within(cardFor('pdf'))
      .getByRole('link', { name: /download/i })
      .getAttribute('href');
    expect(baseHref).toContain(fileId);

    await user.click(screen.getByRole('button', { name: 'Rebuild with the current text' }));

    await waitFor(
      () => {
        const href = within(cardFor('pdf'))
          .getByRole('link', { name: /download/i })
          .getAttribute('href');
        expect(href).not.toContain(fileId);
      },
      { timeout: 10000 },
    );
  }, 15000);

  it('still finds the built PDF when the last artifacts poll predates the run finishing', async () => {
    // Serve the export run's artifacts as empty until its detail has been read as finished, so
    // no artifacts poll ever sees the PDF on its own: the dialog has to read them once more.
    const seenFinished = new Set<string>();
    server.use(
      http.get('*/api/v1/runs/:runId', ({ params }) => {
        const run = db.runs.get(params.runId as string);
        if (run?.baseRunId === RUN_ID && run.status === 'succeeded') seenFinished.add(run.id);
      }),
      http.get('*/api/v1/runs/:runId/artifacts', ({ params }) => {
        const run = db.runs.get(params.runId as string);
        if (run?.baseRunId !== RUN_ID || seenFinished.has(run.id)) return;
        return HttpResponse.json({ items: [], total: 0, limit: 200, offset: 0 });
      }),
    );
    const user = await openExportDialog();

    await user.click(screen.getByRole('button', { name: 'Build PDF' }));

    await waitFor(
      () => {
        expect(within(cardFor('pdf')).getByRole('link', { name: /download/i })).toBeInTheDocument();
      },
      { timeout: 10000 },
    );
  }, 15000);

  it('names what the export it shows warned about, behind one icon (issue #466)', async () => {
    server.use(
      http.get('*/api/v1/runs/:runId/events', ({ params }) => {
        const run = db.runs.get(params.runId as string);
        if (run?.baseRunId !== RUN_ID) return;
        const event = (seq: number, level: string, message: string) => ({
          seq,
          ts: db.now(),
          level,
          stage: 'markdown',
          message,
        });
        return HttpResponse.json({
          items: [
            event(1, 'info', 'Markdown document written'),
            event(
              2,
              'warning',
              "Section 'Blueprints' (1-1) places figure fig_x, which no source has; left out",
            ),
          ],
          total: 2,
          limit: 1000,
          afterSeq: 0,
        });
      }),
    );
    const user = await openExportDialog();
    expect(screen.queryByRole('button', { name: /^Warnings of this export/ })).toBeNull();

    await user.click(screen.getByRole('button', { name: 'Build PDF' }));
    const warnings = await screen.findByRole(
      'button',
      { name: 'Warnings of this export: 1' },
      { timeout: 10000 },
    );
    await user.click(warnings);
    const list = await screen.findByRole('list', { name: 'Warnings of this export' });
    expect(
      within(list)
        .getAllByRole('listitem')
        .map((item) => item.textContent),
    ).toEqual(["Section 'Blueprints' (1-1) places figure fig_x, which no source has; left out"]);
  }, 15000);

  it('shows 409 guidance (and no stuck spinner) when a build is requested while another run is active', async () => {
    db.runs.set('run-active-for-export', {
      id: 'run-active-for-export',
      projectId: PROJECT_ID,
      kind: 'full',
      status: 'running',
      options: DEFAULT_RUN_OPTIONS,
      baseRunId: null,
      targetNodeId: null,
      exitCode: null,
      error: null,
      totalTokens: null,
      totalCostUsd: null,
      resumable: true,
      retryable: false,
      queuedAt: '2026-09-07T00:00:00Z',
      startedAt: '2026-09-07T00:00:01Z',
      finishedAt: null,
    });

    const user = await openExportDialog();
    await user.click(screen.getByRole('button', { name: 'Build PDF' }));

    // Scoped to the dialog itself: the same problem title also surfaces as a global toast
    // (`createQueryClient`'s `MutationCache.onError`), a second, unrelated match for the text.
    const dialog = screen.getByRole('dialog');
    expect(
      await within(dialog).findByText(/a full run is queued or running for this project/i),
    ).toBeInTheDocument();
    expect(within(dialog).getByRole('button', { name: /start a full run/i })).toBeInTheDocument();
    // The build button is still there and clickable - no stuck spinner left behind.
    expect(within(dialog).getByRole('button', { name: 'Build PDF' })).toBeEnabled();
    expect(within(dialog).queryByText(/building/i)).not.toBeInTheDocument();
  });

  it('shows an empty state with a "Start a run" action when the project has no succeeded run', async () => {
    const user = userEvent.setup();
    renderRouterApp('/p/book-reinforcement-learning');
    await screen.findByRole('heading', { name: /Deep Reinforcement Learning/i });

    await user.click(screen.getByRole('button', { name: /^export$/i }));
    expect(await screen.findByText('No succeeded run yet')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /^start a run$/i })).toBeInTheDocument();
  });
});
