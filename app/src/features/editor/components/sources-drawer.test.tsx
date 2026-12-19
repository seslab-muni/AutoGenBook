import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';

import type { BibliographyEntry, Source } from '@/api/types';
import { useUiStore } from '@/stores/ui-store';
import { renderWithProviders } from '@/test/component-test-utils';

import { SourcesDrawer } from './sources-drawer';

function source(id: string, name: string, chunksCount: number | null = 12): Source {
  return {
    id,
    fileId: `file-${id}`,
    name,
    sizeBytes: 1,
    type: 'pdf',
    chunksCount,
    status: 'ready',
    uploadDate: '2026-01-01T00:00:00Z',
    kbSourceId: `${id}_1a2b3c4d`,
  } as Source;
}

const CITATIONS = [
  {
    id: 'kb_s1_1a2b3c4d_page_1_1',
    sourceDoc: 'Gottesman.pdf',
    relevanceScore: 0.9,
    kbSourceId: 's1_1a2b3c4d',
  },
  // A RID-keyed row counts too: the source comes from `kbSourceId`, not from the key.
  {
    id: 'RID:kb:s1_1a2b3c4d:page_4:2',
    sourceDoc: 'Gottesman.pdf',
    relevanceScore: 0.8,
    kbSourceId: 's1_1a2b3c4d',
  },
];

const STYLE = { id: 'apa', title: 'APA 7th edition', format: 'author-date' } as const;

const ENTRIES: BibliographyEntry[] = [
  {
    kbSourceId: 's1_1a2b3c4d',
    sourceId: 's1',
    label: '',
    markdown: 'Gottesman, D. (1997). *Stabilizer codes*.',
    text: 'Gottesman, D. (1997). Stabilizer codes.',
    status: 'verified',
  },
  {
    kbSourceId: 's2_1a2b3c4d',
    sourceId: 's2',
    label: '',
    markdown: 'Knill.pdf',
    text: 'Knill.pdf',
    status: 'missing',
  },
];

function renderDrawer(overrides: Partial<React.ComponentProps<typeof SourcesDrawer>> = {}) {
  const onChangeScope = vi.fn();
  const onClose = vi.fn();
  renderWithProviders(
    <SourcesDrawer
      id="drawer"
      projectId="book-consensus-quantum-2026"
      bibliography={{ style: STYLE, section: [ENTRIES[0]!], book: ENTRIES, loading: false }}
      sources={[source('s1', 'Gottesman.pdf'), source('s2', 'Knill.pdf', null)]}
      failedSources={[]}
      loading={false}
      error={false}
      onRetry={vi.fn()}
      scope={{ kind: 'selected', own: false, fromNodeId: 'ch', sourceIds: ['s1', 's2'] }}
      scopeFromLabel="§3 Quantum codes"
      citations={CITATIONS}
      onChangeScope={onChangeScope}
      onClose={onClose}
      {...overrides}
    />,
  );
  return { onChangeScope, onClose };
}

describe('SourcesDrawer', () => {
  it('lists the effective sources with how often each is cited in the section', () => {
    renderDrawer();
    const items = within(screen.getByRole('list', { name: 'Effective sources' })).getAllByRole(
      'listitem',
    );
    expect(items).toHaveLength(2);
    expect(items[0]).toHaveTextContent('Gottesman.pdf');
    expect(items[0]).toHaveTextContent('12 chunks · 2 passages cited (last run)');
    expect(items[1]).toHaveTextContent('Knill.pdf');
    expect(items[1]).toHaveTextContent('not cited in last run');
    expect(screen.getByText('Scope: inherited from §3 Quantum codes')).toBeInTheDocument();
  });

  it('describes the resolved scope', () => {
    renderDrawer({ scope: { kind: 'all', own: false, fromNodeId: null } });
    expect(screen.getByText('Scope: all project sources')).toBeInTheDocument();
  });

  it('lists failed sources as not searched and shows a loading state', () => {
    renderDrawer({ failedSources: [{ ...source('s3', 'Broken.pdf'), status: 'error' }] });
    expect(screen.getByText('Broken.pdf')).toBeInTheDocument();
    expect(screen.getByText('Indexing failed, not searched')).toBeInTheDocument();
  });

  it('shows a loading line instead of the empty message while sources load', () => {
    renderDrawer({ sources: [], loading: true });
    expect(screen.getByText('Loading sources…')).toBeInTheDocument();
    expect(screen.queryByText(/No sources are attached/)).not.toBeInTheDocument();
  });

  it('shows an error line with Retry instead of an empty message', async () => {
    const user = userEvent.setup();
    const onRetry = vi.fn();
    renderDrawer({ sources: [], error: true, onRetry });
    expect(screen.getByRole('alert')).toHaveTextContent("Couldn't load this project's sources.");
    expect(screen.queryByText(/No sources are attached/)).not.toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Retry' }));
    expect(onRetry).toHaveBeenCalledTimes(1);
  });

  it('ignores Escape that happens outside the drawer', async () => {
    const user = userEvent.setup();
    const { onClose } = renderDrawer();
    await user.keyboard('{Escape}');
    expect(onClose).not.toHaveBeenCalled();
  });

  it('offers Change scope and closes on Escape inside the drawer', async () => {
    const user = userEvent.setup();
    const { onChangeScope, onClose } = renderDrawer();
    await user.click(screen.getByRole('button', { name: 'Change scope' }));
    expect(onChangeScope).toHaveBeenCalledTimes(1);
    await user.keyboard('{Escape}');
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it('says so when the project has no sources', () => {
    renderDrawer({ sources: [] });
    expect(screen.getByText(/No sources are attached/)).toBeInTheDocument();
  });

  it('switches to the Citations list', async () => {
    const user = userEvent.setup();
    const onViewChange = vi.fn();
    renderDrawer({ onViewChange });
    await user.click(screen.getByRole('radio', { name: 'Citations (1)' }));
    expect(onViewChange).toHaveBeenCalledWith('citations');
  });

  it("lists the section's works in the project's style, the whole book on demand", async () => {
    const user = userEvent.setup();
    renderDrawer({ view: 'citations' });
    const list = screen.getByRole('list', { name: 'Bibliography' });
    expect(within(list).getAllByRole('listitem')).toHaveLength(1);
    expect(list).toHaveTextContent('Gottesman, D. (1997). Stabilizer codes.');
    expect(within(list).getByText('Stabilizer codes').tagName).toBe('EM');
    expect(screen.queryByRole('list', { name: 'Effective sources' })).not.toBeInTheDocument();

    await user.click(screen.getByRole('radio', { name: 'Whole book' }));
    expect(within(list).getAllByRole('listitem')).toHaveLength(2);
  });

  it('opens the record editor of a cited source that has no record', async () => {
    const user = userEvent.setup();
    renderDrawer({ view: 'citations' });
    await user.click(screen.getByRole('radio', { name: 'Whole book' }));
    await user.click(screen.getByRole('button', { name: 'No record' }));
    await waitFor(() =>
      expect(useUiStore.getState()).toMatchObject({ activeModal: 'sources', recordSourceId: 's2' }),
    );
    useUiStore.getState().closeModal();
  });
});
