import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';

import type { Source, SourceJob } from '@/api/types';
import { TooltipProvider } from '@/components/ui/tooltip';

import { IndexStatusIcon, RecordStatusIcon } from './source-status-icons';

function job(kind: string, status: SourceJob['status'], error: string | null = null): SourceJob {
  return {
    id: `${kind}-${status}`,
    kind,
    status,
    attempts: 1,
    maxAttempts: 3,
    error,
    availableAt: '2026-12-19T00:00:00Z',
    updatedAt: '2026-12-19T00:00:00Z',
  };
}

function renderIcons(source: Pick<Source, 'status' | 'chunksCount' | 'bibStatus' | 'jobs'>) {
  render(
    <TooltipProvider>
      <IndexStatusIcon source={source} />
      <RecordStatusIcon source={source} />
    </TooltipProvider>,
  );
}

const BASE = { status: 'indexed', chunksCount: 48, bibStatus: 'verified', jobs: [] } as const;

describe('source state icons', () => {
  it.each([
    [{ ...BASE }, 'Indexed · 48 chunks'],
    [{ ...BASE, status: 'ready', chunksCount: null }, 'Indexed on the next run'],
    [{ ...BASE, status: 'ready', jobs: [job('figures', 'running')] }, 'Processing'],
    [{ ...BASE, status: 'error' }, 'Not indexed'],
  ] as const)('names the index state of %j', (source, name) => {
    renderIcons({ ...source, jobs: [...source.jobs] });
    expect(screen.getByRole('img', { name })).toBeInTheDocument();
  });

  it.each([
    [{ ...BASE }, 'Record verified'],
    [{ ...BASE, bibStatus: 'manual' }, 'Record confirmed'],
    [{ ...BASE, bibStatus: 'suggested' }, 'Record to confirm'],
    [{ ...BASE, bibStatus: 'missing' }, 'No record'],
    [
      { ...BASE, bibStatus: 'missing', jobs: [job('bibliography', 'queued')] },
      'Looking up the record',
    ],
    [
      { ...BASE, bibStatus: 'missing', jobs: [job('bibliography', 'failed', 'timeout')] },
      'Record lookup failed: timeout',
    ],
    // A failed re-lookup leaves an existing record standing.
    [
      { ...BASE, bibStatus: 'suggested', jobs: [job('bibliography', 'failed')] },
      'Record to confirm',
    ],
  ] as const)('names the record state of %j', (source, name) => {
    renderIcons({ ...source, jobs: [...source.jobs] });
    expect(screen.getByRole('img', { name })).toBeInTheDocument();
  });

  it('opens the index tooltip from the keyboard', async () => {
    const user = userEvent.setup();
    renderIcons({ ...BASE, jobs: [] });
    await user.tab();
    expect(screen.getByRole('img', { name: 'Indexed · 48 chunks' }).parentElement).toHaveFocus();
    expect(await screen.findByRole('tooltip')).toHaveTextContent('Indexed · 48 chunks');
  });

  it('does not count a record lookup as index processing', () => {
    renderIcons({ ...BASE, jobs: [job('bibliography', 'running')] });
    expect(screen.getByRole('img', { name: 'Indexed · 48 chunks' })).toBeInTheDocument();
  });
});
