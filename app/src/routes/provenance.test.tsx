import userEvent from '@testing-library/user-event';
import { screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import type { BookProvenance } from '@/api/types';
import { db } from '@/mocks/db';
import { FIGURES_PROJECT_ID } from '@/mocks/fixtures';
import { renderRouterApp } from '@/test/router-test-utils';

function record(): BookProvenance {
  const node = [...db.outlineNodes.values()].find((n) => n.projectId === FIGURES_PROJECT_ID)!;
  return {
    sections: [
      {
        nodeId: node.id,
        number: '1.1',
        title: 'Hodnota služby',
        origin: 'system',
        drafts: [
          {
            model: 'qwen3.8-flash-next',
            startedBy: 'Kateřina Novotná',
            at: '2026-12-20T10:00:00Z',
            reviewRounds: 2,
            revisedRounds: 1,
            sources: ['Vargo_Lusch_2004.pdf'],
          },
        ],
        changedAfterDraft: true,
        editors: ['Jiří Dvořák'],
        suggestions: [
          { acceptedBy: 'Jiří Dvořák', requestedBy: 'Žofie Řeháková', at: '2026-12-21T10:00:00Z' },
        ],
        commenters: ['Žofie Řeháková'],
      },
    ],
    facts: {
      sections: 1,
      drafted: 1,
      revised: 1,
      edited: 1,
      byPeople: 0,
      byAssistant: 0,
      unknown: 0,
      suggestions: 1,
      runs: 1,
      web: false,
      models: ['qwen3.8-flash-next'],
      editors: 1,
      commenters: 1,
    },
    language: 'cs',
    statement: [
      '## Jak text vznikl {.unnumbered}',
      'Text vznikl s pomocí systému AutoGenBook.',
      'Systém navrhl 1 z 1 oddílů.',
      'Za obsah textu odpovídají jeho autoři.',
    ],
    enabled: false,
  };
}

describe('how the text came to be (issue #384)', () => {
  it('shows the statement as an export writes it, switches it into exports, and every section', async () => {
    db.provenance = record();
    const user = userEvent.setup();
    renderRouterApp(`/p/${FIGURES_PROJECT_ID}`);
    await user.click(await screen.findByRole('button', { name: /^Export/ }));
    await user.click(await screen.findByRole('button', { name: 'How the text came to be' }));
    const dialog = await screen.findByRole('dialog', { name: 'How the text came to be' });
    expect(await within(dialog).findByRole('heading', { name: 'Jak text vznikl' })).toHaveAttribute(
      'lang',
      'cs',
    );
    expect(within(dialog).getByText('Systém navrhl 1 z 1 oddílů.')).toBeInTheDocument();
    // The authors' declaration closes the statement, as in the exports.
    const closing = within(dialog).getByText('Za obsah textu odpovídají jeho autoři.');
    expect(closing.nextElementSibling).toBeNull();
    const sections = within(dialog).getByRole('list', { name: 'Sections' });
    expect(sections).toHaveTextContent('1.1');
    expect(sections).toHaveTextContent(
      'Drafted by the system · qwen3.8-flash-next · Kateřina Novotná',
    );
    expect(sections).toHaveTextContent('1 / 2');
    expect(sections).toHaveTextContent('Vargo_Lusch_2004.pdf');
    expect(sections).toHaveTextContent('Jiří Dvořák (Žofie Řeháková)');
    expect(
      within(sections).getByRole('img', { name: 'Changed after the draft by' }),
    ).toBeInTheDocument();

    const toggle = within(dialog).getByRole('switch', { name: 'Statement in exports' });
    expect(toggle).not.toBeChecked();
    await user.click(toggle);
    await waitFor(() => expect(db.projects.get(FIGURES_PROJECT_ID)?.aiStatement).toBe(true));
    await waitFor(() => expect(toggle).toBeChecked());
  });
});
