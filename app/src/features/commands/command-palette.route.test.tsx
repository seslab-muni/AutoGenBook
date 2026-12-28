import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it } from 'vitest';

import { http, HttpResponse } from 'msw';

import { db } from '@/mocks/db';
import { server } from '@/mocks/server';
import { useEditorStore } from '@/stores/editor-store';
import { useUiStore } from '@/stores/ui-store';
import { renderRouterApp } from '@/test/router-test-utils';

import { usePaletteStore } from './palette-store';
import { useRevealStore } from './reveal-store';

const LONG = { timeout: 10000 };
const ROUTE = '/p/book-consensus-quantum-2026?node=sec-1-1';
/** `sec-1-1`'s text in the fixtures. */
const SAFETY =
  '### 1.1 Formal Safety and Liveness Definitions\n\n' +
  'A protocol $\\Pi$ satisfies **Byzantine Consensus** if for all executions the following three properties hold:\n\n' +
  '1. **Agreement (Safety):** If correct processes $p_i$ and $p_j$ decide on values $v_i, v_j$, then $v_i = v_j$.\n' +
  '2. **Validity:** If all correct processes propose $v_0$, then any decided value must be $v_0$.\n' +
  '3. **Termination (Liveness):** Every correct process eventually decides on some value $v \\in \\mathcal{V}$.';

beforeEach(() => {
  localStorage.removeItem('autogenbook-recents');
  usePaletteStore.getState().closePalette();
  useUiStore.setState({ outlineOpen: true, activeModal: null, exportFormat: null });
  useEditorStore.getState().setView('write');
});

async function studio() {
  const user = userEvent.setup();
  const app = renderRouterApp(ROUTE);
  await screen.findByRole('tree', { name: 'Outline' }, LONG);
  return { user, ...app };
}

function option(name: RegExp | string) {
  return screen.getByRole('option', { name });
}

describe('command palette (routed, MSW-backed)', () => {
  it('runs a command from Ctrl+Shift+P, and gives the focus back first', async () => {
    const { user } = await studio();
    const row = screen.getByRole('treeitem', { selected: true });
    row.focus();
    await user.keyboard('{Control>}{Shift>}p{/Shift}{/Control}');
    const palette = await screen.findByRole('dialog', { name: 'Commands' }, LONG);
    const box = within(palette).getByRole('combobox');
    expect(box).toHaveValue('>');
    // Typing at once goes after the `>`, not over it.
    await user.keyboard('hide outline');
    expect(box).toHaveValue('>hide outline');
    expect(option(/Hide outline pane/)).toHaveAttribute('aria-selected', 'true');
    await user.keyboard('{Enter}');
    expect(await screen.findByRole('button', { name: 'Show outline pane' })).toBeInTheDocument();
    expect(screen.queryByRole('dialog', { name: 'Commands' })).toBeNull();
  }, 20000);

  it('opened by a click on the header field, gives the focus back to where the user was', async () => {
    const { user } = await studio();
    const row = screen.getByRole('treeitem', { selected: true });
    const field = screen.getByRole('button', { name: 'Search' });
    row.focus();
    await user.click(field);
    await screen.findByRole('dialog', { name: 'Search' }, LONG);
    await user.keyboard('{Escape}');
    await waitFor(() => expect(row).toHaveFocus());

    // A command that moves nothing (it acts on the rows) leaves the focus at the row too.
    await user.click(field);
    await screen.findByRole('dialog', { name: 'Search' }, LONG);
    await user.keyboard('>dense outline');
    await user.keyboard('{Enter}');
    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Commands' })).toBeNull());
    expect(screen.getByRole('treeitem', { selected: true })).toHaveFocus();
  }, 20000);

  it('opened from the field by keyboard, or clicked with nothing focused, gives it back to the field', async () => {
    const { user } = await studio();
    const field = screen.getByRole('button', { name: 'Search' });
    field.focus();
    await user.keyboard('{Enter}');
    await screen.findByRole('dialog', { name: 'Search' }, LONG);
    await user.keyboard('{Escape}');
    await waitFor(() => expect(field).toHaveFocus());

    (document.activeElement as HTMLElement).blur();
    await user.click(field);
    await screen.findByRole('dialog', { name: 'Search' }, LONG);
    await user.keyboard('{Escape}');
    await waitFor(() => expect(field).toHaveFocus());
  }, 20000);

  it('shows why a command cannot run, in its row, and Enter on it does nothing', async () => {
    const { user } = await studio();
    const row = screen.getByRole('treeitem', { selected: true });
    row.focus();
    await user.keyboard('{F1}');
    const palette = await screen.findByRole('dialog', { name: 'Commands' }, LONG);
    await user.type(within(palette).getByRole('combobox'), 'undo outline');
    expect(option(/Undo outline edit/)).toHaveTextContent('Nothing to undo.');
    await user.keyboard('{Enter}');
    expect(screen.getByRole('dialog', { name: 'Commands' })).toBeInTheDocument();
    await user.keyboard('{Escape}');
    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Commands' })).toBeNull());
    expect(row).toHaveFocus();
  }, 20000);

  it('moves with the arrows, wrapping at both ends, and takes a choice in a second step', async () => {
    const { user } = await studio();
    await user.keyboard('{Control>}{Shift>}p{/Shift}{/Control}');
    const palette = await screen.findByRole('dialog', { name: 'Commands' }, LONG);
    const options = within(palette).getAllByRole('option');
    expect(options[0]).toHaveAttribute('aria-selected', 'true');
    await user.keyboard('{ArrowUp}');
    expect(options.at(-1)).toHaveAttribute('aria-selected', 'true');
    await user.keyboard('{ArrowDown}');
    expect(options[0]).toHaveAttribute('aria-selected', 'true');

    await user.type(within(palette).getByRole('combobox'), 'export');
    await user.keyboard('{Enter}');
    const box = within(palette).getByRole('combobox');
    expect(box).toHaveValue('');
    expect(box).toHaveAttribute('placeholder', 'Format');
    expect(screen.getByRole('dialog', { name: 'Export' })).toBe(palette);
    // Backspace in the empty second step goes back to the commands, and Enter takes it again.
    await user.keyboard('{Backspace}');
    expect(within(palette).getByRole('combobox')).toHaveValue('>export');
    await user.keyboard('{Enter}');
    await user.type(box, 'pdf');
    await user.keyboard('{Enter}');
    expect(await screen.findByRole('heading', { name: 'Export', level: 2 }, LONG)).toBeVisible();
  }, 20000);

  it('goes to a section by number with Ctrl+P, and lists it first next time', async () => {
    const { user, router } = await studio();
    await user.keyboard('{Control>}p{/Control}');
    const palette = await screen.findByRole('dialog', { name: 'Search' }, LONG);
    const box = within(palette).getByRole('combobox');
    expect(box).toHaveValue('');
    await user.type(box, '2.1');
    // The section goes first; the text's hits come after it.
    await waitFor(() =>
      expect(within(palette).getAllByRole('option')[0]).toHaveTextContent(
        'Surface Code Syndrome Extraction Cycles',
      ),
    );
    expect(within(palette).getAllByRole('option')[0]).toHaveAttribute('aria-selected', 'true');
    await user.keyboard('{Enter}');
    await waitFor(() =>
      expect((router.state.location.search as { node?: string }).node).toBe('sec-2-1'),
    );

    await user.keyboard('{Control>}p{/Control}');
    const again = await screen.findByRole('dialog', { name: 'Search' });
    // The ways in first, then the sections visited lately.
    await waitFor(() =>
      expect(
        within(within(again).getByRole('group', { name: 'Sections' })).getAllByRole('option')[0],
      ).toHaveTextContent('Surface Code Syndrome Extraction Cycles'),
    );
    expect(within(again).getByRole('option', { name: /Search in the book/ })).toBeInTheDocument();
    // Enter on the empty box still goes to the section visited last.
    await user.keyboard('{Enter}');
    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Search' })).toBeNull());
    expect((router.state.location.search as { node?: string }).node).toBe('sec-2-1');
    await user.keyboard('{Control>}p{/Control}');
    await screen.findByRole('dialog', { name: 'Search' });
    // Ctrl+Shift+P while open switches to the commands.
    await user.keyboard('{Control>}{Shift>}p{/Shift}{/Control}');
    expect(within(screen.getByRole('dialog')).getByRole('combobox')).toHaveValue('>');
  }, 20000);

  it('lists every shortcut with ?, grouped by where it works, searchable', async () => {
    const { user } = await studio();
    await user.keyboard('{Control>}{Shift>}p{/Shift}{/Control}');
    const palette = await screen.findByRole('dialog', { name: 'Commands' }, LONG);
    await user.type(within(palette).getByRole('combobox'), 'keyboard');
    await user.keyboard('{Enter}');
    const list = await screen.findByRole('dialog', { name: 'Keyboard shortcuts' }, LONG);
    expect(within(list).getByRole('combobox')).toHaveValue('?');
    for (const group of ['Anywhere', 'Outline', 'Write view', 'Source view']) {
      expect(within(list).getByRole('group', { name: group })).toBeInTheDocument();
    }
    const write = within(list).getByRole('group', { name: 'Write view' });
    expect(
      within(write).getByRole('option', { name: 'Heading 2: Ctrl+Shift+2, or Ctrl+Alt+2' }),
    ).toBeInTheDocument();
    await user.keyboard('citation');
    // In both views (issue #487): the Write view's group and the Source view's.
    expect(
      within(list)
        .getAllByRole('option')
        .map((item) => item.getAttribute('aria-label')),
    ).toEqual([
      'Insert citation: Ctrl+Shift+B, or Ctrl+Alt+K',
      'Insert citation: Ctrl+Shift+B, or Ctrl+Alt+K',
    ]);
    // `?` typed in the box is the same list.
    const box = within(list).getByRole('combobox');
    await user.clear(box);
    await user.type(box, '>');
    await user.clear(box);
    await user.type(box, '?save');
    expect(screen.getByRole('dialog', { name: 'Keyboard shortcuts' })).toBeInTheDocument();
    expect(
      within(list)
        .getAllByRole('option')
        .map((item) => item.getAttribute('aria-label')),
    ).toEqual(['Save now: Ctrl+S', 'Save now: Ctrl+S']);
  }, 20000);

  it('searches the book with Ctrl+Shift+F and opens the section with the hit selected', async () => {
    const { user, router } = await studio();
    await user.keyboard('{Control>}{Shift>}f{/Shift}{/Control}');
    const palette = await screen.findByRole('dialog', { name: 'Search in the book' }, LONG);
    expect(within(palette).getByRole('combobox')).toHaveValue('%');
    await user.keyboard('ROTATED lattice');
    const hit = await within(palette).findByRole('option', { name: /^2\.1 Surface Code/ }, LONG);
    expect(within(hit).getByText('rotated lattice', { selector: 'mark' })).toBeInTheDocument();
    await user.keyboard('{Enter}');
    await waitFor(() =>
      expect((router.state.location.search as { node?: string }).node).toBe('sec-2-1'),
    );
    // The open section takes the request: the hit is selected in its editor.
    await waitFor(() => expect(useRevealStore.getState().request).toBeNull(), LONG);
    await waitFor(() =>
      expect(screen.queryByRole('dialog', { name: 'Search in the book' })).toBeNull(),
    );
    expect(usePaletteStore.getState().query).toBeNull();
  }, 30000);

  it('lists the passages the server finds by meaning after the exact hits, and opens one at its place', async () => {
    const passage =
      '2. **Validity:** If all correct processes propose $v_0$, then any decided value must be $v_0$.';
    const asked: string[] = [];
    server.use(
      http.post('*/api/v1/projects/:projectId/search', async ({ request }) => {
        const { query } = (await request.json()) as { query: string };
        asked.push(query);
        return HttpResponse.json({
          results: [
            {
              nodeId: 'sec-1-1',
              sectionNumber: '1.1',
              title: 'Formal Safety and Liveness Definitions',
              start: 0,
              end: 0,
              snippet:
                'Validity: If all correct processes propose $v_0$, then any decided value must be $v_0$.',
              score: 0.4,
              match: 'meaning',
            },
          ].map((hit) => ({
            ...hit,
            start: SAFETY.indexOf(passage),
            end: SAFETY.indexOf(passage) + passage.length,
          })),
          index: { state: 'ready', sections: 6, indexed: 6 },
        });
      }),
    );
    const { user, router } = await studio();
    await user.keyboard('{Control>}{Shift>}f{/Shift}{/Control}');
    const palette = await screen.findByRole('dialog', { name: 'Search in the book' }, LONG);
    await user.keyboard('rotated lattice');
    // The exact hit at once; the server's passage joins under it when its answer comes.
    await within(palette).findByRole('option', { name: /^2\.1 Surface Code/ }, LONG);
    const meaning = await within(palette).findByRole(
      'option',
      { name: /^1\.1 Formal Safety/ },
      LONG,
    );
    const options = within(palette).getAllByRole('option');
    expect(options.indexOf(meaning)).toBe(options.length - 1);
    expect(asked).toEqual(['rotated lattice']); // once typing paused, not per keystroke
    await user.keyboard('{ArrowDown}');
    expect(meaning).toHaveAttribute('aria-selected', 'true');
    await user.keyboard('{Enter}');
    await waitFor(() =>
      expect((router.state.location.search as { node?: string }).node).toBe('sec-1-1'),
    );
    await waitFor(() => expect(useRevealStore.getState().request).toBeNull(), LONG);
  }, 30000);

  it('says once that meaning search needs your own key, and opens the account settings', async () => {
    db.llmKeyPolicy = 'required';
    server.use(
      http.post('*/api/v1/projects/:projectId/search', () =>
        HttpResponse.json({
          results: [],
          index: { state: 'unavailable', sections: 6, indexed: 6 },
        }),
      ),
    );
    const { user } = await studio();
    await user.keyboard('{Control>}{Shift>}f{/Shift}{/Control}');
    const palette = await screen.findByRole('dialog', { name: 'Search in the book' }, LONG);
    await user.keyboard('rotated lattice');
    await within(palette).findByRole('option', { name: /^2\.1 Surface Code/ }, LONG);
    const way = await within(palette).findByRole(
      'button',
      { name: 'Search by meaning needs your LLM API key' },
      LONG,
    );
    await user.click(way);
    expect(await screen.findByRole('heading', { name: 'Account' }, LONG)).toBeInTheDocument();
  }, 30000);

  it("shows the server's weak matches only in the search mode, where nothing else was found", async () => {
    const passage =
      '2. **Validity:** If all correct processes propose $v_0$, then any decided value must be $v_0$.';
    const asked: string[] = [];
    server.use(
      http.post('*/api/v1/projects/:projectId/search', async ({ request }) => {
        asked.push(((await request.json()) as { query: string }).query);
        return HttpResponse.json({
          results: [
            {
              nodeId: 'sec-1-1',
              sectionNumber: '1.1',
              title: 'Formal Safety and Liveness Definitions',
              start: SAFETY.indexOf(passage),
              end: SAFETY.indexOf(passage) + passage.length,
              snippet:
                'Validity: If all correct processes propose $v_0$, then any decided value must be $v_0$.',
              score: 0.016,
              match: 'weak',
            },
          ],
          index: { state: 'ready', sections: 6, indexed: 6 },
        });
      }),
    );
    const { user, router } = await studio();
    // The combined view: a typed command name must not pull in unrelated passages.
    await user.keyboard('{Control>}p{/Control}');
    const combined = await screen.findByRole('dialog', { name: 'Search' }, LONG);
    await user.keyboard('xylophone tuning');
    await waitFor(() => expect(asked).toEqual(['xylophone tuning']), LONG);
    await new Promise((resolve) => setTimeout(resolve, 800)); // the answer applied, as above
    expect(within(combined).queryByRole('option', { name: /weak match/ })).toBeNull();
    await user.keyboard('{Escape}');
    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Search' })).toBeNull());

    await user.keyboard('{Control>}{Shift>}f{/Shift}{/Control}');
    const palette = await screen.findByRole('dialog', { name: 'Search in the book' }, LONG);
    await user.keyboard('xylophone tuning');
    const weak = await within(palette).findByRole('option', { name: /\(weak match\)$/ }, LONG);
    expect(weak).toHaveAccessibleName(/^1\.1 Formal Safety/);
    expect(within(palette).getAllByRole('option')).toHaveLength(1);
    await user.keyboard('{Enter}');
    await waitFor(() =>
      expect((router.state.location.search as { node?: string }).node).toBe('sec-1-1'),
    );
  }, 30000);

  it('keeps the exact hits when the server search fails, and drops an answer once the query changes', async () => {
    let fail = true;
    server.use(
      http.post('*/api/v1/projects/:projectId/search', () =>
        fail
          ? HttpResponse.json({ title: 'Bad Gateway', status: 502 }, { status: 502 })
          : HttpResponse.json({
              results: [
                {
                  nodeId: 'sec-1-1',
                  sectionNumber: '1.1',
                  title: 'Formal Safety and Liveness Definitions',
                  start: 4,
                  end: 46,
                  snippet: '1.1 Formal Safety and Liveness Definitions',
                  score: 0.4,
                  match: 'meaning',
                },
              ],
              index: { state: 'ready', sections: 6, indexed: 6 },
            }),
      ),
    );
    const { user } = await studio();
    await user.keyboard('{Control>}{Shift>}f{/Shift}{/Control}');
    const palette = await screen.findByRole('dialog', { name: 'Search in the book' }, LONG);
    await user.keyboard('rotated lattice');
    await within(palette).findByRole('option', { name: /^2\.1 Surface Code/ }, LONG);
    await new Promise((resolve) => setTimeout(resolve, 800));
    // No error page: the exact hit stays, alone.
    expect(within(palette).getAllByRole('option')).toHaveLength(1);
    expect(screen.queryByText('Something went wrong')).toBeNull();
    expect(screen.getByRole('tree', { name: 'Outline', hidden: true })).toBeInTheDocument();

    fail = false;
    await user.keyboard(' code');
    const meaning = await within(palette).findByRole('option', { name: /found by meaning/ }, LONG);
    expect(meaning).toHaveAccessibleName(/^1\.1 Formal Safety/);
    // Typing again: the answer for the words before is not shown with the new ones.
    await user.keyboard('x');
    expect(within(palette).queryByRole('option', { name: /found by meaning/ })).toBeNull();
  }, 30000);

  it("runs the open section's commands: view switch, refused in the wrong view, Chapter options, and from the shortcut list", async () => {
    const { user } = await studio();
    await screen.findByRole('radio', { name: 'Write', checked: true }, LONG);
    await user.keyboard('{Control>}{Shift>}p{/Shift}{/Control}');
    await screen.findByRole('dialog', { name: 'Commands' }, LONG);
    await user.keyboard('switch to the source');
    await user.keyboard('{Enter}');
    expect(await screen.findByRole('radio', { name: 'Source', checked: true })).toBeInTheDocument();

    await user.keyboard('{Control>}{Shift>}p{/Shift}{/Control}');
    const palette = await screen.findByRole('dialog', { name: 'Commands' });
    // Formatting works in both views (issue #487); figures are placed in the Write view only.
    await user.keyboard('editor bold');
    expect(within(palette).getAllByRole('option')[0]).toHaveTextContent('Editor: BoldCtrl+B');
    await user.clear(within(palette).getByRole('combobox'));
    await user.type(within(palette).getByRole('combobox'), '>insert figure');
    expect(within(palette).getAllByRole('option')[0]).toHaveTextContent(
      'Figures are placed in the Write view of a Markdown section',
    );
    // The shortcut list lists the formatting keys under both views.
    await user.clear(within(palette).getByRole('combobox'));
    await user.type(within(palette).getByRole('combobox'), '?bold');
    expect(
      within(palette)
        .getAllByRole('option')
        .map((item) => item.getAttribute('aria-label')),
    ).toEqual(['Bold: Ctrl+B', 'Bold: Ctrl+B']);
    await user.keyboard('{Escape}');

    // The shortcut list runs a shortcut's command where one is registered (no selection: it says so).
    await user.keyboard('{Control>}{Shift>}p{/Shift}{/Control}');
    const list = await screen.findByRole('dialog', { name: 'Commands' });
    await user.clear(within(list).getByRole('combobox'));
    await user.type(within(list).getByRole('combobox'), '?comment on');
    await user.keyboard('{Enter}');
    expect(await screen.findByText(/Select the text to comment on/, {}, LONG)).toBeInTheDocument();

    await user.keyboard('{Control>}{Shift>}p{/Shift}{/Control}');
    await screen.findByRole('dialog', { name: 'Commands' });
    await user.keyboard('chapter options');
    await user.keyboard('{Enter}');
    expect(await screen.findByRole('dialog', { name: 'Chapter options' }, LONG)).toBeVisible();
  }, 30000);

  it('opens from the header field under it, and one box finds sections, commands and text, each capped', async () => {
    const { user } = await studio();
    const field = screen.getByRole('button', { name: 'Search' });
    expect(field).toHaveAttribute('aria-haspopup', 'dialog');
    expect(field).toHaveTextContent('Ctrl+P');
    // A character typed on the field starts the search with it.
    field.focus();
    // Two keys before the palette is up: both arrive.
    await user.keyboard('se');
    const palette = await screen.findByRole('dialog', { name: 'Search' }, LONG);
    const box = within(palette).getByRole('combobox');
    expect(box).toHaveValue('se');
    await user.keyboard('ction');
    await waitFor(() =>
      expect(within(palette).getByRole('group', { name: 'In the text' })).toBeInTheDocument(),
    );
    const groups = within(palette)
      .getAllByRole('group')
      .map(
        (group) =>
          group.getAttribute('aria-labelledby') && group.textContent?.split(/(?=[A-Z])/)[0],
      );
    expect(groups.length).toBeGreaterThan(1);
    expect(within(palette).getByRole('group', { name: 'Sections' })).toBeInTheDocument();
    expect(within(palette).getByRole('group', { name: 'Commands' })).toBeInTheDocument();
    // Capped: five of each kind and a row to see all of it.
    const commands = within(palette).getByRole('group', { name: 'Commands' });
    const more = within(commands).getByRole('option', { name: 'Show all commands' });
    expect(within(commands).getAllByRole('option')).toHaveLength(6);
    await user.click(more);
    expect(box).toHaveValue('>section');
  }, 30000);
});
