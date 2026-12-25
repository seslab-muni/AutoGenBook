import { screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';

import type { UsageRow } from '@/api/types';
import { db } from '@/mocks/db';
import { MOCK_USER } from '@/mocks/fixtures';
import { renderWithProviders } from '@/test/component-test-utils';

import { UsagePanel } from './usage-panel';

function row(overrides: Partial<UsageRow>): UsageRow {
  return {
    userId: MOCK_USER.id,
    userName: MOCK_USER.displayName,
    projectId: 'p1',
    projectTitle: 'Course text',
    runs: 0,
    runTokens: 0,
    runCostUsd: null,
    ownKeyRuns: 0,
    ownKeyTokens: 0,
    ownKeyCostUsd: null,
    suggestions: 0,
    suggestionTokens: 0,
    suggestionCostUsd: null,
    tokens: 0,
    costUsd: null,
    unpriced: 0,
    ...overrides,
  };
}

describe('UsagePanel (issue #364)', () => {
  it('sums the rows per project and per account, with the runs on own keys and unpriced ones', async () => {
    const user = userEvent.setup();
    db.isAdmin = true;
    db.usageRows = [
      row({
        runs: 2,
        ownKeyRuns: 1,
        runTokens: 1500,
        tokens: 1500,
        runCostUsd: 0.5,
        costUsd: 0.5,
        unpriced: 1,
      }),
      row({ userId: 'k', userName: 'Karel', runs: 1, suggestions: 3, tokens: 2300, costUsd: 1.27 }),
      row({ projectId: 'p2', projectTitle: 'Other book', runs: 1, tokens: 10, costUsd: 0.01 }),
    ];
    renderWithProviders(<UsagePanel scope={{ kind: 'all' }} groupBy="choose" />);
    const table = await screen.findByRole('table');
    // By project: Course text sums both people.
    const course = within(table).getByRole('row', { name: /Course text/ });
    expect(course).toHaveTextContent('3,800');
    expect(within(table).getByRole('row', { name: /Total/ })).toHaveTextContent('$1.78');
    expect(within(course).getByText(/without a price/)).toBeInTheDocument();
    expect(within(course).getByText(/On the starter's own key/)).toBeInTheDocument();

    await user.click(screen.getByRole('radio', { name: 'Accounts' }));
    const karel = within(screen.getByRole('table')).getByRole('row', { name: /Karel/ });
    expect(karel).toHaveTextContent('2,300');
    expect(within(screen.getByRole('table')).getAllByRole('row')[1]).toHaveTextContent('Karel');
  });
});
