/**
 * Whether the keyboard, rather than a pointer, acted last on the page: a key press since the last
 * press of a mouse, a pen or a finger. A preview shown on focus (a citation chip's, a figure
 * reference's) asks it, so focus that a tap or a click brought - or that a dialog hands back after
 * one - previews nothing, while the keyboard's focus still does.
 *
 * Read from the events themselves, not from the device's media features (`(hover: hover)` names
 * only the primary input, `(any-hover)` only that some input could hover): a tablet with a
 * trackpad or a touchscreen laptop switches between both inputs from one moment to the next.
 * Listened for from the module's first import, before any component asks; nothing has acted yet
 * counts as the keyboard, so focus placed before any input still shows its preview.
 */
let keyboardLast = true;

if (typeof document !== 'undefined') {
  document.addEventListener(
    'pointerdown',
    () => {
      keyboardLast = false;
    },
    true,
  );
  document.addEventListener(
    'keydown',
    () => {
      keyboardLast = true;
    },
    true,
  );
}

export function keyboardActedLast(): boolean {
  return keyboardLast;
}
