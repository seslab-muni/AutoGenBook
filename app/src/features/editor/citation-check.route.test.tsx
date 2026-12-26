import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it } from 'vitest';

import {
  EVIDENCE_NODE,
  EVIDENCE_PROJECT,
  seedEvidence,
} from '@/features/editor/__fixtures__/citation-evidence';
import { db } from '@/mocks/db';
import { useEditorStore } from '@/stores/editor-store';
import { renderRouterApp } from '@/test/router-test-utils';

// One test per file: it mounts the manuscript chunk.
const LONG = { timeout: 10000 };

beforeEach(() => useEditorStore.setState({ view: 'write' }));

describe('checking the citations an author added (issue #386)', () => {
  it('runs the check from the section header and the chips follow it', async () => {
    const { k1 } = seedEvidence();
    const user = userEvent.setup();
    renderRouterApp(`/p/${EVIDENCE_PROJECT}?node=${EVIDENCE_NODE}`);
    const chips = () => [
      ...document.querySelectorAll<HTMLElement>(`.md-editor [data-cite-signature="${k1}"]`),
    ];
    await waitFor(() => expect(chips()[1]).toHaveAttribute('data-cite-status', 'unchecked'), LONG);

    await user.click(screen.getByRole('button', { name: 'Check citations' }));
    // While it runs, the same place cancels it.
    expect(
      await screen.findByRole('button', { name: 'Cancel the citation check' }, LONG),
    ).toBeInTheDocument();
    const run = [...db.runs.values()].find((r) => r.kind === 'citation_check')!;
    expect(run.targetNodeId).toBe(EVIDENCE_NODE);
    await waitFor(() => expect(chips()[1]).toHaveAttribute('data-cite-status', 'checked'), LONG);
    expect(
      await screen.findByRole('button', { name: 'Check citations' }, LONG),
    ).toBeInTheDocument();
  }, 30000);
});
