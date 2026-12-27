import { fireEvent } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import { keyboardActedLast } from './input-modality';

describe('keyboardActedLast', () => {
  it('follows the last press: a key, then a finger, a mouse or a pen', () => {
    fireEvent.keyDown(document.body, { key: 'Tab' });
    expect(keyboardActedLast()).toBe(true);
    for (const pointerType of ['touch', 'mouse', 'pen']) {
      fireEvent.pointerDown(document.body, { pointerType });
      expect(keyboardActedLast()).toBe(false);
      fireEvent.keyDown(document.body, { key: 'ArrowDown' });
      expect(keyboardActedLast()).toBe(true);
    }
  });

  it('hears a press another listener stops (it listens in the capture phase)', () => {
    const stopper = document.createElement('div');
    document.body.append(stopper);
    stopper.addEventListener('pointerdown', (event) => event.stopPropagation());
    fireEvent.keyDown(document.body, { key: 'Tab' });
    fireEvent.pointerDown(stopper, { pointerType: 'touch' });
    expect(keyboardActedLast()).toBe(false);
    stopper.remove();
  });
});
