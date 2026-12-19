import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';

import { db } from '@/mocks/db';
import { server } from '@/mocks/server';
import { renderRouterApp } from '@/test/router-test-utils';

const LONG = { timeout: 10000 };
const PROJECT = 'book-consensus-quantum-2026';
const NODE = 'sec-1-1';
const ROUTE = `/p/${PROJECT}?node=${NODE}`;

const kb = (sourceId: string) => db.sources.get(sourceId)!.kbSourceId;

let signature = '';
let citationRequests: string[] = [];

beforeEach(() => {
  const lamport = kb('file-lamport-1982-source');
  const castro = kb('file-castro-liskov-pbft-source');
  signature = `kb_${lamport}_page_3_1|kb_${castro}_page_2`;
  const node = db.outlineNodes.get(NODE)!;
  db.outlineNodes.set(NODE, {
    ...node,
    contentMarkdown: `Agreement holds [kb_${lamport}_page_3_1] [kb_${castro}_page_2].\n`,
  });
  citationRequests = [];
  server.events.on('request:start', ({ request }) => {
    const url = new URL(request.url);
    if (url.pathname.endsWith('/citations')) citationRequests.push(url.search);
  });
});

afterEach(() => {
  server.events.removeAllListeners();
});

const chip = () => screen.findByTestId(`citation-chip-${signature}`, {}, LONG);

describe('Citations in the project style (issue #176, routed, MSW-backed)', () => {
  it('shows a cluster as its rendered text and its full references on hover', async () => {
    const user = userEvent.setup();
    renderRouterApp(ROUTE);

    // The project has no style of its own: the API renders the language default (numeric).
    await waitFor(async () => expect(await chip()).toHaveTextContent('[1, 2]'), LONG);

    // Hovered until it shows: a refetch may replace the chip element under the pointer meanwhile.
    const tooltip = await waitFor(async () => {
      await user.unhover(await chip());
      await user.hover(await chip());
      return await screen.findByRole('tooltip', {}, { timeout: 1000 });
    }, LONG);
    expect(tooltip).toHaveTextContent('The Byzantine Generals Problem');
    // A suggested record is cited by the file name until it is confirmed (issue #241).
    expect(tooltip).toHaveTextContent('PBFT_TOCS.pdf');
    expect(tooltip).not.toHaveTextContent('Practical Byzantine Fault Tolerance');
    expect(tooltip).toHaveTextContent('p. 3');
    expect(tooltip).toHaveTextContent('p. 2');
    expect(await chip()).toHaveAttribute('aria-describedby', tooltip.id);

    await user.keyboard('{Escape}');
    await waitFor(() => expect(screen.queryByRole('tooltip')).toBeNull(), LONG);
  }, 20000);

  it('re-renders every chip when the style changes, and the PDF hint is an icon', async () => {
    const user = userEvent.setup();
    renderRouterApp(ROUTE);
    await waitFor(async () => expect(await chip()).toHaveTextContent('[1, 2]'), LONG);

    await user.click(screen.getByRole('button', { name: /^\d+ sources?$/ }));
    await user.click(await screen.findByRole('radio', { name: /^Citations/ }));
    const list = await screen.findByRole('list', { name: 'Bibliography' });
    await waitFor(() => expect(within(list).getAllByRole('listitem')).toHaveLength(2), LONG);
    expect(screen.getByRole('img', { name: /next run/ })).toBeInTheDocument();

    await user.click(screen.getByRole('combobox', { name: 'Citation style' }));
    await user.click(await screen.findByRole('option', { name: 'APA 7th edition' }));

    await waitFor(async () =>
      expect(await chip()).toHaveTextContent(
        '(Lamport et al., 1982, p. 3; Castro_Liskov_PBFT_TOCS.pdf, n.d., p. 2)',
      ),
    );
    expect(db.projects.get(PROJECT)?.citationStyle).toBe('apa');
    expect(citationRequests.at(-1)).toBe('?style=apa');
  }, 20000);

  it('keeps a cluster the API has not rendered as its sources until the rendering catches up', async () => {
    // A rendering that knows no cluster: the chip reads as file names and pages.
    server.use(
      http.get('*/api/v1/projects/:projectId/citations', () =>
        HttpResponse.json({
          style: { id: 'apa', title: 'APA 7th edition', format: 'author-date' },
          language: 'en',
          clusters: {},
          bibliography: [],
          unresolved: [],
        }),
      ),
    );
    renderRouterApp(ROUTE);
    await waitFor(async () =>
      expect(await chip()).toHaveTextContent(
        'Lamport_1982_ByzantineGenerals.pdf, p. 3; Castro_Liskov_PBFT_TOCS.pdf, p. 2',
      ),
    );
  }, 20000);
});
