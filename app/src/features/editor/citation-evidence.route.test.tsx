import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { NodeSelection } from 'prosemirror-state';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it } from 'vitest';

import {
  EVIDENCE_NODE,
  EVIDENCE_PROJECT,
  seedEvidence,
} from '@/features/editor/__fixtures__/citation-evidence';
import { editorInternals } from '@/features/editor/wysiwyg/dom-test-utils';
import { posOf, select, type } from '@/features/editor/wysiwyg/test-harness';
import { useEditorStore } from '@/stores/editor-store';
import { renderRouterApp } from '@/test/router-test-utils';

// One test per file: it mounts the manuscript chunk.
const LONG = { timeout: 10000 };

beforeEach(() => useEditorStore.setState({ view: 'write' }));

describe('the passage and check behind each citation, in the editable Write view (issue #367)', () => {
  it('marks each chip by its check and opens its excerpt, source and page', async () => {
    const { k1, k2 } = seedEvidence();
    const user = userEvent.setup();
    renderRouterApp(`/p/${EVIDENCE_PROJECT}?node=${EVIDENCE_NODE}`);

    const chips = (key: string) => [
      ...document.querySelectorAll<HTMLElement>(`.md-editor [data-cite-signature="${key}"]`),
    ];
    await waitFor(() => {
      const [checked, handAdded] = chips(k1);
      expect(checked).toHaveAttribute('data-cite-status', 'checked');
      expect(handAdded).toHaveAttribute('data-cite-status', 'unchecked');
      expect(chips(k2)[0]).toHaveAttribute('data-cite-status', 'flagged');
      expect(chips(k2)[1]).toHaveAttribute('data-cite-status', 'partial');
    }, LONG);
    const [checked, handAdded] = chips(k1);
    const [flagged, partly] = chips(k2);
    // Named as it reads with its status and keys, never by its key, never "verified"; and not by
    // colour alone: each has its own icon.
    const name = (chip: HTMLElement) =>
      chip.closest('[data-md-kind="citation"]')!.getAttribute('aria-label')!;
    const keys = '. Press Space to open the passage and its check, Enter to edit in Source.';
    expect(name(checked!)).toMatch(
      new RegExp(`^Citation \\S.*, Auto-check passed${keys.replace(/\./g, '\\.')}$`),
    );
    expect(name(flagged!)).toMatch(/, Auto-check flagged\. Press Space/);
    expect(name(partly!)).toMatch(/, Auto-check found partial support\. Press Space/);
    expect(name(handAdded!)).toMatch(/, Not auto-checked\. Press Space/);
    const all = [checked!, partly!, flagged!, handAdded!];
    for (const chip of all) expect(name(chip)).not.toContain('kb_');
    expect(document.body).not.toHaveTextContent(/verified/i);
    const icons = all.map((chip) => chip.querySelector('svg')?.innerHTML);
    expect(new Set(icons).size).toBe(4);
    // The colours rank the statuses (the owner's decision): passed neutral, partly supported amber,
    // flagged red and bolder; the icon still tells each apart without colour.
    expect(checked!.className).not.toMatch(/warning|destructive/);
    expect(partly!.className).toContain('bg-warning/15');
    expect(partly!.className).not.toContain('destructive');
    expect(flagged!.className).toContain('bg-destructive/12');
    expect(flagged!.className).toContain('font-semibold');
    expect(handAdded!.className).toContain('border-dashed');

    // The keyboard (issues #476, #485): the selection moved onto the atom peeks its card; Space
    // pins the same card, with focus - the atom stays selected underneath, with no toolbar.
    const { view: editorView } = editorInternals();
    const atom = flagged!.closest('[data-md-kind="citation"]')!;
    let atomPos = -1;
    editorView.state.doc.descendants((_node, pos) => {
      if (atomPos < 0 && editorView.nodeDOM(pos) === atom) atomPos = pos;
    });
    act(() => editorView.focus());
    fireEvent.keyDown(editorView.dom, { key: 'ArrowRight' });
    act(() => {
      editorView.dispatch(
        editorView.state.tr.setSelection(NodeSelection.create(editorView.state.doc, atomPos)),
      );
    });
    const peek = await screen.findByRole('tooltip', {}, LONG);
    expect(peek).toHaveTextContent('p. 2');
    fireEvent.keyDown(editorView.dom, { key: ' ' });
    const pinned = await screen.findByRole('dialog', {}, LONG);
    expect(pinned).toBe(peek);
    expect(document.querySelector('[role="tooltip"]')).toBeNull();
    expect(screen.queryByRole('toolbar', { name: 'Selection actions' })).toBeNull();
    await waitFor(() => expect(pinned).toHaveFocus(), LONG);
    await user.keyboard('{Escape}');
    await waitFor(() => expect(document.querySelector('[data-citation-card]')).toBeNull(), LONG);
    // Focus is back in the editor, on the atom still selected, and the card does not come back.
    await waitFor(() => expect(editorView.dom).toHaveFocus(), LONG);
    expect(editorView.state.selection).toBeInstanceOf(NodeSelection);

    await user.click(flagged!);
    const card = await screen.findByRole('dialog', {}, LONG);
    expect(within(card).getByText('Auto-check flagged')).toBeInTheDocument();
    expect(card).toHaveTextContent('Nothing about networks here.');
    expect(card).toHaveTextContent('p. 2');
    // The click selected the atom: still no toolbar beside the card.
    expect(screen.queryByRole('toolbar', { name: 'Selection actions' })).toBeNull();
    await user.click(within(card).getByRole('button', { name: 'Show in the sources' }));
    await waitFor(() => expect(document.querySelector('[data-citation-card]')).toBeNull(), LONG);
    expect(await screen.findByRole('list', { name: 'Bibliography' }, LONG)).toBeInTheDocument();

    // Typing into the judged paragraph: none of its citations is checked any more.
    const { view } = editorInternals();
    act(() => {
      select(view, posOf(view, 'loyal', 0));
      type(view, 'very ');
    });
    await waitFor(() => {
      expect(chips(k1)[0]).toHaveAttribute('data-cite-status', 'unchecked');
      expect(chips(k2)[0]).toHaveAttribute('data-cite-status', 'unchecked');
      // Its own paragraph unchanged: the partly supported citation keeps its status.
      expect(chips(k2)[1]).toHaveAttribute('data-cite-status', 'partial');
    }, LONG);
  }, 30000);
});
