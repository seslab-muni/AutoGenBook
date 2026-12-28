import { act, fireEvent, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';

import { FigureCaptionPopover } from './figure-caption-popover';

function open() {
  const resolve = vi.fn();
  render(<FigureCaptionPopover request={{ current: 'Old', x: 10, y: 10, resolve }} />);
  return resolve;
}

describe('FigureCaptionPopover', () => {
  it('applies with Enter and cancels with Escape', async () => {
    const user = userEvent.setup();
    const resolve = open();
    const input = screen.getByRole('textbox', { name: 'Caption' });
    expect(input).toHaveFocus();
    await user.clear(input);
    await user.type(input, 'New{Enter}');
    expect(resolve).toHaveBeenLastCalledWith('New');
    await user.keyboard('{Escape}');
    expect(resolve).toHaveBeenLastCalledWith(null);
  });

  it('cancels on a press elsewhere or a scroll, not on a press inside', () => {
    const resolve = open();
    fireEvent.pointerDown(screen.getByRole('textbox', { name: 'Caption' }), { pointerId: 1 });
    fireEvent.pointerUp(screen.getByRole('textbox', { name: 'Caption' }), { pointerId: 1 });
    expect(resolve).not.toHaveBeenCalled();
    fireEvent.pointerDown(document.body, { pointerId: 2 });
    fireEvent.pointerUp(document.body, { pointerId: 2 });
    expect(resolve).toHaveBeenCalledWith(null);
    resolve.mockClear();
    fireEvent.scroll(document);
    expect(resolve).toHaveBeenCalledWith(null);
  });

  // Issue #506: nothing stays open after focus moves elsewhere.
  it('cancels when focus moves outside it', () => {
    const resolve = open();
    const elsewhere = document.createElement('button');
    document.body.append(elsewhere);
    act(() => elsewhere.focus());
    expect(resolve).toHaveBeenCalledWith(null);
    elsewhere.remove();
  });
});
