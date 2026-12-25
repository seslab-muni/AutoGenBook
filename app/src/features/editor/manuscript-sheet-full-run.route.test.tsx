import { screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it } from 'vitest';

import { db } from '@/mocks/db';
import { useEditorStore } from '@/stores/editor-store';
import { renderRouterApp } from '@/test/router-test-utils';
import { DEFAULT_RUN_OPTIONS } from '@/test/run-options-fixture';

// One test per file for routed studio tests that mount the manuscript chunk: see
// `manuscript-sheet-readonly.route.test.tsx`.
const LONG = { timeout: 10000 };

beforeEach(() => useEditorStore.setState({ view: 'write' }));

describe('Studio editor pane (routed) — a full run is queued (#364)', () => {
  it('makes an unlocked section read-only until it is locked, since the run would replace it', async () => {
    const user = userEvent.setup();
    db.runs.set('run-full-queued', {
      id: 'run-full-queued',
      projectId: 'book-reinforcement-learning',
      kind: 'full',
      status: 'queued',
      options: DEFAULT_RUN_OPTIONS,
      baseRunId: null,
      targetNodeId: null,
      exitCode: null,
      error: null,
      totalTokens: null,
      totalCostUsd: null,
      resumable: false,
      retryable: false,
      queuedAt: '2026-12-25T00:00:00Z',
      startedAt: null,
      finishedAt: null,
      startedById: null,
      startedByName: null,
    });
    renderRouterApp('/p/book-reinforcement-learning?node=rl-sec-1-1');
    expect(
      await screen.findByText(/A full run will replace this section/, {}, LONG),
    ).toBeInTheDocument();
    expect(screen.queryByRole('textbox', { name: 'Section text' })).not.toBeInTheDocument();

    await user.click(await screen.findByRole('button', { name: /^Lock content/ }, LONG));
    expect(await screen.findByRole('textbox', { name: 'Section text' }, LONG)).toBeInTheDocument();
    expect(screen.queryByText(/A full run will replace this section/)).not.toBeInTheDocument();
  }, 30000);
});
