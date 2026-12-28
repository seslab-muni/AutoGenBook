/**
 * Marks a control that acts on the text's selection without being the text (issue #506): the
 * formatting row and its menus, the selection toolbar. A press or focus there leaves the
 * selection toolbar open; anywhere else outside the text closes it (`SelectionLayer`).
 */
export const ACTS_ON_TEXT = { 'data-acts-on-text': '' } as const;

const ACTS_ON_TEXT_SELECTOR = '[data-acts-on-text]';

/** `target` is in the text (`text`) or in a control that acts on its selection. */
export function belongsToText(target: EventTarget | null, text: Element | null): boolean {
  if (!(target instanceof Node)) return false;
  if (text?.contains(target)) return true;
  const element = target instanceof Element ? target : target.parentElement;
  return Boolean(element?.closest(ACTS_ON_TEXT_SELECTOR));
}

/**
 * A press on a scroll container's own scrollbar (not on its content): scrolling, not a press
 * outside. Its target is the container, and the point lies past its client area.
 */
export function onScrollbar(event: PointerEvent): boolean {
  const target = event.target;
  if (!(target instanceof HTMLElement)) return false;
  return (
    (target.clientWidth > 0 && event.offsetX >= target.clientWidth) ||
    (target.clientHeight > 0 && event.offsetY >= target.clientHeight)
  );
}

/**
 * Focus back to the text after one of its forms closed (the link address, a caption, the citation
 * picker), unless focus already went somewhere else - a Tab or a press out of the form, which
 * cancelled it (issue #506). Focus in the closing form, or nowhere, goes back.
 */
export function backToText(focus: () => void): void {
  const active = document.activeElement;
  if (!active || active === document.body || active.closest(ACTS_ON_TEXT_SELECTOR)) focus();
}

/**
 * Calls `onOutside` for a press that began and ended outside `inside` (issue #506), decided when
 * the pointer is let go: a press that turns into a scroll (a finger panning the page, a pen or
 * mouse dragging a scrollbar, overlay ones included) or that the browser cancels is not a press.
 * A drag that begins in `inside` never counts, wherever it ends. Returns the clean-up.
 */
export function onPressOutside(
  inside: (target: EventTarget | null) => boolean,
  onOutside: () => void,
): () => void {
  let pressed: number | null = null;
  const forget = () => {
    pressed = null;
  };
  const onDown = (event: PointerEvent) => {
    pressed = inside(event.target) || onScrollbar(event) ? null : event.pointerId;
  };
  const onUp = (event: PointerEvent) => {
    if (pressed !== null && event.pointerId === pressed) onOutside();
    pressed = null;
  };
  document.addEventListener('pointerdown', onDown, true);
  document.addEventListener('pointerup', onUp, true);
  document.addEventListener('pointercancel', forget, true);
  document.addEventListener('scroll', forget, true);
  return () => {
    document.removeEventListener('pointerdown', onDown, true);
    document.removeEventListener('pointerup', onUp, true);
    document.removeEventListener('pointercancel', forget, true);
    document.removeEventListener('scroll', forget, true);
  };
}
