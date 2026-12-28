import { act, fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { LinkPopover } from './link-popover';

// Issue #506: nothing stays open over the text after a press or focus elsewhere.
describe('LinkPopover', () => {
  const open = () => {
    const resolve = vi.fn();
    render(
      <>
        <LinkPopover request={{ current: null, x: 10, y: 10, resolve }} />
        <button type="button">Elsewhere</button>
      </>,
    );
    return resolve;
  };

  it('cancels on a press outside it, not on one inside', () => {
    const resolve = open();
    const press = (target: Element) => {
      fireEvent.pointerDown(target, { pointerId: 1 });
      fireEvent.pointerUp(target, { pointerId: 1 });
    };
    press(screen.getByRole('textbox'));
    expect(resolve).not.toHaveBeenCalled();
    // A finger panning the page from outside it is not a press: the address typed stays.
    fireEvent.pointerDown(document.body, { pointerId: 2 });
    fireEvent.pointerCancel(document.body, { pointerId: 2 });
    expect(resolve).not.toHaveBeenCalled();
    press(screen.getByRole('button', { name: 'Elsewhere' }));
    expect(resolve).toHaveBeenCalledWith(null);
  });

  it('cancels when focus moves outside it', () => {
    const resolve = open();
    act(() => screen.getByRole('button', { name: 'Elsewhere' }).focus());
    expect(resolve).toHaveBeenCalledWith(null);
  });
});
