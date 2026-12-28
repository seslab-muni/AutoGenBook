import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useRef, useState } from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { useEditorSelectionStore } from '@/stores/editor-selection-store';
import { useTextSurfaceStore } from '@/stores/text-surface-store';
import { ACTS_ON_TEXT, onScrollbar } from '@/features/editor/lib/acts-on-text';
import { SelectionLayer } from './selection-layer';

function Harness({
  text,
  enabled = true,
  onComment = vi.fn(),
  onFocusThread = vi.fn(),
  highlights = [],
  onPrompt,
  onChip,
}: {
  text: string;
  enabled?: boolean;
  onComment?: (a: unknown) => void;
  onFocusThread?: (id: string) => void;
  highlights?: { id: string; kind: string; start: number; end: number; hidden: boolean }[];
  onPrompt?: (a: unknown) => void;
  onChip?: (chip: string, a: unknown) => void;
}) {
  const pane = useRef<HTMLDivElement>(null);
  return (
    <div ref={pane} tabIndex={0} data-testid="pane">
      <SelectionLayer
        view="source"
        text={text}
        region={null}
        cmView={null}
        geometry={null}
        paneRef={pane}
        enabled={enabled}
        highlights={highlights}
        onComment={onComment}
        onFocusThread={onFocusThread}
        onPrompt={onPrompt}
        onChip={onChip}
      />
    </div>
  );
}

const select = (from: number, to: number) =>
  act(() => useEditorSelectionStore.getState().setSelection({ from, to, line: 1, column: 1 }));

beforeEach(() => useEditorSelectionStore.getState().setSelection(null));

describe('SelectionLayer', () => {
  it('shows the bar for a real selection, not for a whitespace-only one or when commenting is off', async () => {
    const text = '    word and more';
    const { rerender } = render(<Harness text={text} />);
    select(0, 4);
    expect(screen.queryByRole('toolbar')).not.toBeInTheDocument();
    select(4, 8);
    expect(await screen.findByRole('toolbar', { name: 'Selection actions' })).toBeInTheDocument();
    rerender(<Harness text={text} enabled={false} />);
    expect(screen.queryByRole('toolbar')).not.toBeInTheDocument();
  });

  // Issue #485: a click on a citation selected its atom, and the bar came up over the card it pinned.
  it('shows no bar for one atom a click or the keyboard selected, and still the shortcut comments on it', async () => {
    const user = userEvent.setup();
    const onComment = vi.fn();
    const text = 'Claim [@k1] and more.';
    render(<Harness text={text} onComment={onComment} />);
    for (const atom of ['citation', 'figref', 'math', 'figure']) {
      act(() =>
        useEditorSelectionStore
          .getState()
          .setSelection({ from: 6, to: 11, line: 1, column: 7, atom }),
      );
      expect(screen.queryByRole('toolbar'), atom).not.toBeInTheDocument();
      expect(useTextSurfaceStore.getState().toolbar).toBe(false);
    }
    screen.getByTestId('pane').focus();
    await user.keyboard('{Control>}{Shift>}m{/Shift}{/Control}');
    expect(onComment).toHaveBeenCalledWith(expect.objectContaining({ quote: '[@k1]' }));
    // A text range that holds a citation is text a person selected: the bar, and it says so.
    select(0, 15);
    expect(await screen.findByRole('toolbar', { name: 'Selection actions' })).toBeInTheDocument();
    expect(useTextSurfaceStore.getState().toolbar).toBe(true);
  });

  it('gives way to a form at the text and to a pinned citation card', async () => {
    render(<Harness text="Some words here." />);
    select(0, 10);
    expect(await screen.findByRole('toolbar')).toBeInTheDocument();
    for (const surface of ['form', 'pinned'] as const) {
      act(() => useTextSurfaceStore.setState({ [surface]: true }));
      expect(screen.queryByRole('toolbar'), surface).not.toBeInTheDocument();
      act(() => useTextSurfaceStore.setState({ [surface]: false }));
      expect(await screen.findByRole('toolbar')).toBeInTheDocument();
    }
  });

  it('Ctrl+Alt+M comments on a selection (trimmed), and Escape dismisses the bar until the selection changes', async () => {
    const user = userEvent.setup();
    const onComment = vi.fn();
    render(<Harness text="  hello world  " onComment={onComment} />);
    select(0, 15);
    await screen.findByRole('toolbar');
    screen.getByTestId('pane').focus();
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('toolbar')).not.toBeInTheDocument();
    select(0, 14);
    await screen.findByRole('toolbar');
    await user.keyboard('{Control>}{Alt>}m{/Alt}{/Control}');
    expect(onComment).toHaveBeenCalledWith(expect.objectContaining({ quote: 'hello world' }));
  });

  it('Ctrl+Shift+M comments and Ctrl+Shift+Space prompts (the defaults; Ctrl+Alt stays secondary)', async () => {
    const user = userEvent.setup();
    const onComment = vi.fn();
    const onPrompt = vi.fn();
    render(<Harness text="hello world" onComment={onComment} onPrompt={onPrompt} />);
    select(0, 5);
    await screen.findByRole('toolbar');
    screen.getByTestId('pane').focus();
    await user.keyboard('{Control>}{Shift>}M{/Shift}{/Control}');
    expect(onComment).toHaveBeenCalledWith(expect.objectContaining({ quote: 'hello' }));
    select(0, 5);
    await user.keyboard('{Control>}{Shift>} {/Shift}{/Control}');
    expect(onPrompt).toHaveBeenCalledWith(expect.objectContaining({ quote: 'hello' }));
  });

  it('brings the bar back when the same text is selected again after the selection collapsed', async () => {
    const user = userEvent.setup();
    render(<Harness text="hello world" />);
    select(0, 5);
    await screen.findByRole('toolbar');
    screen.getByTestId('pane').focus();
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('toolbar')).not.toBeInTheDocument();
    select(5, 5);
    select(0, 5);
    expect(await screen.findByRole('toolbar')).toBeInTheDocument();
  });

  it('with only a caret inside a highlight, Ctrl+Alt+M focuses its card instead of commenting', async () => {
    const user = userEvent.setup();
    const onComment = vi.fn();
    const onFocusThread = vi.fn();
    render(
      <Harness
        text="some highlighted words here"
        onComment={onComment}
        onFocusThread={onFocusThread}
        highlights={[{ id: 'thread-1', kind: 'comment', start: 5, end: 16, hidden: false }]}
      />,
    );
    select(8, 8);
    screen.getByTestId('pane').focus();
    await user.keyboard('{Control>}{Alt>}m{/Alt}{/Control}');
    expect(onFocusThread).toHaveBeenCalledWith('thread-1');
    expect(onComment).not.toHaveBeenCalled();
  });

  describe('copilot entry points', () => {
    it('Prompt… and a chip hand over the selection as an anchor, trimmed, and dismiss the bar', async () => {
      const user = userEvent.setup();
      const onPrompt = vi.fn();
      const onChip = vi.fn();
      render(<Harness text="  hello 𝒫 world  " onPrompt={onPrompt} onChip={onChip} />);
      select(0, 17);
      await user.click(await screen.findByRole('button', { name: 'Prompt…' }));
      // Code points: the quote and its offsets count 𝒫 once.
      expect(onPrompt).toHaveBeenCalledWith(
        expect.objectContaining({ quote: 'hello 𝒫 world', start: 2, end: 15 }),
      );
      expect(screen.queryByRole('toolbar')).not.toBeInTheDocument();

      select(0, 16);
      await user.click(await screen.findByRole('button', { name: 'Add proof' }));
      expect(onChip).toHaveBeenCalledWith(
        'Add proof',
        expect.objectContaining({ quote: 'hello 𝒫 world' }),
      );
    });

    it('Ctrl+Alt+P prompts about the selection, and says what to do without one', async () => {
      const user = userEvent.setup();
      const onPrompt = vi.fn();
      render(<Harness text="hello world" onPrompt={onPrompt} />);
      select(3, 3);
      screen.getByTestId('pane').focus();
      await user.keyboard('{Control>}{Alt>}p{/Alt}{/Control}');
      expect(onPrompt).not.toHaveBeenCalled();
      select(0, 5);
      await screen.findByRole('toolbar');
      await user.keyboard('{Control>}{Alt>}p{/Alt}{/Control}');
      expect(onPrompt).toHaveBeenCalledWith(expect.objectContaining({ quote: 'hello' }));
    });

    it('does nothing for Ctrl+Alt+P, and shows no Prompt…, when there is no copilot handler', async () => {
      const user = userEvent.setup();
      render(<Harness text="hello world" />);
      select(0, 5);
      await screen.findByRole('toolbar');
      expect(screen.queryByRole('button', { name: 'Prompt…' })).not.toBeInTheDocument();
      screen.getByTestId('pane').focus();
      await user.keyboard('{Control>}{Alt>}p{/Alt}{/Control}');
      expect(screen.queryByRole('region')).not.toBeInTheDocument();
    });

    it('refuses to prompt about a passage that is too long', async () => {
      const user = userEvent.setup();
      const onPrompt = vi.fn();
      render(<Harness text={'x'.repeat(20_001)} onPrompt={onPrompt} />);
      select(0, 20_001);
      await user.click(await screen.findByRole('button', { name: 'Prompt…' }));
      expect(onPrompt).not.toHaveBeenCalled();
    });
  });

  it('takes the keys only inside the pane, before any handler in it, and leaves Ctrl+Alt+P alone without a copilot', () => {
    const onComment = vi.fn();
    render(
      <>
        <Harness text="hello world" onComment={onComment} />
        <input aria-label="Elsewhere" />
      </>,
    );
    select(0, 5);
    const outside = new KeyboardEvent('keydown', {
      key: 'm',
      code: 'KeyM',
      ctrlKey: true,
      altKey: true,
      bubbles: true,
      cancelable: true,
    });
    screen.getByRole('textbox', { name: 'Elsewhere' }).dispatchEvent(outside);
    expect(onComment).not.toHaveBeenCalled();
    expect(outside.defaultPrevented).toBe(false);

    // A handler inside the pane that stops the key cannot keep it from the pane.
    const inner = document.createElement('span');
    inner.addEventListener('keydown', (event) => event.stopPropagation());
    screen.getByTestId('pane').append(inner);
    const inside = new KeyboardEvent('keydown', {
      key: 'm',
      code: 'KeyM',
      ctrlKey: true,
      altKey: true,
      bubbles: true,
      cancelable: true,
    });
    act(() => {
      inner.dispatchEvent(inside);
    });
    expect(onComment).toHaveBeenCalledOnce();
    expect(inside.defaultPrevented).toBe(true);

    const prompt = new KeyboardEvent('keydown', {
      key: 'p',
      code: 'KeyP',
      ctrlKey: true,
      altKey: true,
      bubbles: true,
      cancelable: true,
    });
    screen.getByTestId('pane').dispatchEvent(prompt);
    expect(prompt.defaultPrevented).toBe(false);
  });
});

/** The Write view: the text (`data-markdown-root`) in a scrolling region, things around it. */
function WriteHarness({ text }: { text: string }) {
  const pane = useRef<HTMLDivElement>(null);
  const [region, setRegion] = useState<HTMLDivElement | null>(null);
  return (
    <div>
      <header>
        <button type="button">App header</button>
      </header>
      <div ref={pane} tabIndex={0} data-testid="pane">
        <div ref={setRegion} data-testid="region">
          <div data-markdown-root="" tabIndex={0} data-testid="text">
            {text}
          </div>
          <div data-testid="beside">beside the sheet</div>
        </div>
        <div role="toolbar" aria-label="Formatting" {...ACTS_ON_TEXT}>
          <button type="button">Bold</button>
        </div>
        <SelectionLayer
          view="write"
          text={text}
          region={region}
          cmView={null}
          geometry={null}
          paneRef={pane}
          ownsSelection
          enabled
          highlights={[]}
          onComment={vi.fn()}
          onFocusThread={vi.fn()}
        />
      </div>
      <button type="button">Outline</button>
    </div>
  );
}

// Issue #506: a press outside the editor does not change ProseMirror's selection, and the bar stayed.
describe('SelectionLayer: a press or focus outside the text', () => {
  const bar = () => screen.queryByRole('toolbar', { name: 'Selection actions' });
  /** A press that begins and ends on `target` (decided on letting go). */
  const press = (target: Element) => {
    fireEvent.pointerDown(target, { pointerId: 1 });
    fireEvent.pointerUp(target, { pointerId: 1 });
  };
  const showBar = async () => {
    select(0, 4);
    expect(await screen.findByRole('toolbar', { name: 'Selection actions' })).toBeInTheDocument();
  };

  it('closes the bar on a press outside, in any of several places; the selection is left alone', async () => {
    render(<WriteHarness text="Some words here." />);
    for (const outside of [
      () => screen.getByTestId('beside'),
      () => screen.getByRole('button', { name: 'App header' }),
      () => screen.getByRole('button', { name: 'Outline' }),
    ]) {
      await showBar();
      press(outside());
      expect(bar()).not.toBeInTheDocument();
      // The same selection: still closed. The store's selection is untouched.
      select(0, 4);
      expect(bar()).not.toBeInTheDocument();
      expect(useEditorSelectionStore.getState().selection).toMatchObject({ from: 0, to: 4 });
      // A new selection brings it back.
      select(0, 9);
      expect(await screen.findByRole('toolbar', { name: 'Selection actions' })).toBeInTheDocument();
      select(0, 0);
    }
  });

  it('keeps it for a press in the text, on the bar, on the formatting row or a scrollbar, and for a drag ending outside', async () => {
    render(<WriteHarness text="Some words here." />);
    await showBar();
    press(screen.getByTestId('text'));
    press(bar()!);
    press(screen.getByRole('button', { name: 'Bold' }));
    // A drag that began in the text and was let go outside it.
    fireEvent.pointerDown(screen.getByTestId('text'), { pointerId: 1 });
    fireEvent.pointerUp(screen.getByRole('button', { name: 'Outline' }), { pointerId: 1 });
    expect(bar()).toBeInTheDocument();
    const region = screen.getByTestId('region');
    Object.defineProperty(region, 'clientWidth', { configurable: true, value: 100 });
    expect(
      onScrollbar({ target: region, offsetX: 104, offsetY: 5 } as unknown as PointerEvent),
    ).toBe(true);
    expect(
      onScrollbar({ target: region, offsetX: 40, offsetY: 5 } as unknown as PointerEvent),
    ).toBe(false);
  });

  it('keeps it when a press outside turns into a scroll or the browser cancels it (a finger panning)', async () => {
    render(<WriteHarness text="Some words here." />);
    await showBar();
    const beside = screen.getByTestId('beside');
    fireEvent.pointerDown(beside, { pointerId: 2, pointerType: 'touch' });
    fireEvent.pointerCancel(beside, { pointerId: 2, pointerType: 'touch' });
    fireEvent.pointerUp(beside, { pointerId: 2, pointerType: 'touch' });
    expect(bar()).toBeInTheDocument();
    fireEvent.pointerDown(beside, { pointerId: 3, pointerType: 'pen' });
    fireEvent.scroll(screen.getByTestId('region'));
    fireEvent.pointerUp(beside, { pointerId: 3, pointerType: 'pen' });
    expect(bar()).toBeInTheDocument();
    // A tap: gone.
    fireEvent.pointerDown(beside, { pointerId: 4, pointerType: 'touch' });
    fireEvent.pointerUp(beside, { pointerId: 4, pointerType: 'touch' });
    expect(bar()).not.toBeInTheDocument();
  });

  it('keeps the bar of a selection dragged from beside the text into it', async () => {
    render(<WriteHarness text="Some words here." />);
    await showBar();
    // The press begins beside the text; the drag makes a new selection; it is let go in the text.
    fireEvent.pointerDown(screen.getByTestId('beside'), { pointerId: 1 });
    select(0, 9);
    fireEvent.pointerUp(screen.getByTestId('text'), { pointerId: 1 });
    expect(await screen.findByRole('toolbar', { name: 'Selection actions' })).toBeInTheDocument();
    // ...or let go beside it again: only the selection the press found is closed, not the new one.
    fireEvent.pointerDown(screen.getByTestId('beside'), { pointerId: 2 });
    select(0, 14);
    fireEvent.pointerUp(screen.getByTestId('beside'), { pointerId: 2 });
    expect(bar()).toBeInTheDocument();
  });

  it('brings it back for the same words selected anew with a press in the text', async () => {
    render(<WriteHarness text="Some words here." />);
    await showBar();
    press(screen.getByTestId('beside'));
    expect(bar()).not.toBeInTheDocument();
    press(screen.getByTestId('text'));
    expect(await screen.findByRole('toolbar', { name: 'Selection actions' })).toBeInTheDocument();
  });

  it('closes it when focus moves outside the text or the window loses focus, not for focus in the text', async () => {
    render(<WriteHarness text="Some words here." />);
    await showBar();
    act(() => screen.getByTestId('text').focus());
    expect(bar()).toBeInTheDocument();
    act(() => screen.getByRole('button', { name: 'Outline' }).focus());
    expect(bar()).not.toBeInTheDocument();
    select(0, 9);
    expect(await screen.findByRole('toolbar', { name: 'Selection actions' })).toBeInTheDocument();
    // Focus into a frame inside the page (an extension's bubble): the selection stays, so does the bar.
    const frame = document.createElement('iframe');
    document.body.append(frame);
    act(() => frame.focus());
    act(() => {
      window.dispatchEvent(new Event('blur'));
    });
    await act(() => new Promise((resolve) => setTimeout(resolve, 10)));
    expect(bar()).toBeInTheDocument();
    frame.remove();
    act(() => screen.getByTestId('text').focus());
    // Another window: gone.
    act(() => {
      window.dispatchEvent(new Event('blur'));
    });
    await waitFor(() => expect(bar()).not.toBeInTheDocument());
  });

  it('a press outside while it gives way to a form closes it for good', async () => {
    render(<WriteHarness text="Some words here." />);
    await showBar();
    act(() => useTextSurfaceStore.setState({ form: true }));
    expect(bar()).not.toBeInTheDocument();
    press(screen.getByTestId('beside'));
    act(() => useTextSurfaceStore.setState({ form: false }));
    expect(bar()).not.toBeInTheDocument();
  });
});
